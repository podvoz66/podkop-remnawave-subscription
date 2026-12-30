import asyncio
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import redemption_mount
from concurrent.futures import ThreadPoolExecutor
from redemption_backend import DurableStore, RedemptionGate, REDEEM_PATH
from delivery_contract import ticket_digest
from provisioning_contract import Denied
from existing_wizard_adapter import BOOTSTRAP_SHA256

KEY = b"\x00"*32
ENV = {"username":"new-router","bootstrapSha256":BOOTSTRAP_SHA256,
       "expiresEpoch":200,"rebootAfter":0,"subscriptionUrl":"https://subs.example.invalid/synthetic-private-path",
       "tailscaleAuthKey":"fixture-private-key-not-real"}
DIGEST = "1"*64

class TestDurable(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix="router-delivery-test-")
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/"tickets.sqlite3"
        self.store=DurableStore(self.path,KEY,"subs.example.invalid")
    def issue(self, **kw):
        return self.store.issue(ENV,200,100,operation_digest=DIGEST,
          **dict(protected_owner_display=True,native_delivery_verifier=lambda *args:True,**kw))
    def test_ciphertext_and_durable_dedup(self):
        ticket=self.issue()
        contents=self.path.read_bytes()
        self.assertNotIn(ticket.encode(),contents)
        self.assertNotIn(ENV["tailscaleAuthKey"].encode(),contents)
        self.assertNotIn(ENV["subscriptionUrl"].encode(),contents)
        self.assertIn(ticket_digest(ticket).encode(),contents)
        second_store=DurableStore(self.path,KEY,"subs.example.invalid")
        self.assertEqual(json.loads(second_store.consume_if_valid(ticket_digest(ticket),150)),ENV)
        self.assertIsNone(self.store.consume_if_valid(ticket_digest(ticket),151))
        with self.assertRaisesRegex(Denied,"ALREADY_ISSUED"):
            self.issue()
    def test_concurrent_atomic_consume(self):
        ticket=self.issue()
        stores=[DurableStore(self.path,KEY,"subs.example.invalid") for _ in range(8)]
        with ThreadPoolExecutor(8) as pool:
            replies=list(pool.map(lambda s:s.consume_if_valid(ticket_digest(ticket),150),stores))
        self.assertEqual(sum(r is not None for r in replies),1)
    def test_expired_consumed_and_invalid(self):
        ticket=self.issue()
        self.assertIsNone(self.store.consume_if_valid(ticket_digest(ticket),200))
        self.assertIsNone(self.store.consume_if_valid(ticket_digest(ticket),150))
        self.assertIsNone(self.store.consume_if_valid("0"*64,150))
    def test_tamper_no_retry(self):
        ticket=self.issue()
        with sqlite3.connect(self.path) as con:
            con.execute("UPDATE tickets SET sealed=?", (b"tamper",))
        self.assertIsNone(self.store.consume_if_valid(ticket_digest(ticket),150))
        self.assertIsNone(self.store.consume_if_valid(ticket_digest(ticket),150))
    def test_file_mode_and_symlink(self):
        os.chmod(self.path,0o644)
        with self.assertRaisesRegex(Denied,"STATE_FILE"):
            DurableStore(self.path,KEY,"subs.example.invalid")
        os.chmod(self.path,0o600)
        link=self.path.with_name("link")
        link.symlink_to(self.path)
        with self.assertRaisesRegex(Denied,"STATE_FILE"):
            DurableStore(link,KEY,"subs.example.invalid")
    def test_issue_policy(self):
        with self.assertRaisesRegex(Denied,"DELIVERY_UNAVAILABLE"):
            self.store.issue(ENV,200,100,operation_digest=DIGEST,
                protected_owner_display=False,native_delivery_verifier=lambda *a:True)
        with self.assertRaisesRegex(Denied,"NATIVE_GRANT"):
            self.store.issue(ENV,200,100,operation_digest=DIGEST,
                protected_owner_display=True,native_delivery_verifier=lambda *a:False)
        with self.assertRaisesRegex(Denied,"ENVELOPE"):
            self.store.issue(dict(ENV,subscriptionUrl="https://else.invalid/x"),200,100,operation_digest=DIGEST,
                protected_owner_display=True,native_delivery_verifier=lambda *a:True)
    def test_asgi_exact_route_without_touching_original(self):
        ticket=self.issue()
        original_calls=[]
        async def original(scope,receive,send):
            original_calls.append(scope["path"])
        async def call(path,method="POST",admitted=True,query=b"",body=None):
            data=body if body is not None else ("ticket="+ticket).encode()
            gate=RedemptionGate(original,self.store,lambda:admitted,now=lambda:150)
            headers=[(b"content-type",b"application/x-www-form-urlencoded"),(b"content-length",str(len(data)).encode())]
            messages=[]
            async def recv(): return {"type":"http.request","body":data,"more_body":False}
            async def send(msg): messages.append(msg)
            await gate({"type":"http","path":path,"raw_path":path.encode("ascii"),"method":method,"query_string":query,"headers":headers},recv,send)
            return messages
        for method,admitted,query,body in (("GET",True,b"",None),("POST",False,b"",None),
             ("POST",True,b"ticket=x",None),("POST",True,b"",b"x"*72)):
            reply=asyncio.run(call(REDEEM_PATH,method,admitted,query,body))
            self.assertEqual(reply[0]["status"],404)
        self.assertEqual(asyncio.run(call("/mcp")),[])
        self.assertEqual(original_calls,["/mcp"])
        reply=asyncio.run(call(REDEEM_PATH))
        self.assertEqual(reply[0]["status"],200)
        self.assertIn((b"cache-control",b"no-store, private"),reply[0]["headers"])
        self.assertEqual(json.loads(reply[1]["body"]),ENV)
        self.assertEqual(asyncio.run(call(REDEEM_PATH))[0]["status"],404)

class TestMount(unittest.TestCase):
    def test_unadmitted_original(self):
        original=object()
        with patch.object(redemption_mount,"read_admission",return_value=None), patch.object(redemption_mount,"load_key") as lk:
            self.assertEqual(redemption_mount.mount_if_admitted(original,"/unused"),(original,None))
            lk.assert_not_called()
    def test_missing_credential_original(self):
        original=object()
        cfg={"subscription_host":"subs.example.invalid"}
        with patch.object(redemption_mount,"read_admission",return_value=cfg), patch.object(redemption_mount,"load_key",side_effect=ValueError()):
            self.assertEqual(redemption_mount.mount_if_admitted(original,"/unused"),(original,None))
    def test_admission_revoked_without_restart(self):
        original=object(); cfg={"subscription_host":"subs.example.invalid"}; fake_store=object()
        with patch.object(redemption_mount,"read_admission",side_effect=[cfg,cfg,None]), patch.object(redemption_mount,"load_key",return_value=KEY), patch.object(redemption_mount,"DurableStore",return_value=fake_store):
            gate, store=redemption_mount.mount_if_admitted(original,"/unused")
            self.assertIs(store,fake_store)
            self.assertIs(gate.original,original)
            self.assertTrue(gate.admitted())
            self.assertFalse(gate.admitted())

if __name__=="__main__":
    unittest.main(verbosity=2)
