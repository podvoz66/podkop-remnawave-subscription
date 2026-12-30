import shlex
import subprocess
import threading
import unittest
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from delivery_contract import *
from provisioning_contract import plan, Denied
from test_provisioning_contract import POLICY, REQ, NOW

ROUTE=DeliveryRoute("https://owner.example.invalid/authorized-redeem","subs.example.invalid",True,True,True,True)
TICKET="a"*64
BODY,_=plan(REQ,replace(POLICY,bootstrap_sha=BOOTSTRAP_SHA256),NOW)

class FixtureStore:
    """Atomic lock fixture; not a production persistent or secret store."""
    def __init__(self):
        self.lock=threading.Lock()
        self.pending={ticket_digest(TICKET):(100,"synthetic-sealed-envelope")}
    def consume_if_valid(self,digest,now):
        with self.lock:
            row=self.pending.get(digest)
            if row is None or now>=row[0]:
                return None
            del self.pending[digest]
            return row[1]

class TestDelivery(unittest.TestCase):
    def test_command_syntax_and_no_provider_values(self):
        c=shell_command(ROUTE,TICKET,BODY,100)
        self.assertEqual(shlex.split(c)[:2],["sh","-c"])
        rc=subprocess.run(["sh","-n"],input=shlex.split(c)[2],text=True,capture_output=True)
        self.assertEqual(rc.returncode,0,rc.stderr)
        self.assertIn(BOOTSTRAP_SHA256,c)
        self.assertIn("TAILSCALE_AUTHKEY=",c)
        self.assertIn("file:",c)
        self.assertIn("--data-binary @-",c)
        self.assertIn("--max-redirs 0",c)
        self.assertNotIn("tskey-auth-",c)
        self.assertLess(c.index("sha256sum -c"),c.index("--request POST"))
    def test_delivery_unproven(self):
        with self.assertRaisesRegex(Denied,"DELIVERY_UNAVAILABLE"):
            shell_command(replace(ROUTE,secure_atomic_consume=False),TICKET,BODY,100)
    def test_insecure_route_denied(self):
        for v in ("http://owner.example.invalid/path","https://user@owner.example.invalid/path",
                  "https://owner.example.invalid/path?secret=1","https://owner.example.invalid:444/path"):
            with self.subTest(v=v):
                with self.assertRaisesRegex(Denied,"DELIVERY_ROUTE"):
                    shell_command(replace(ROUTE,redeem_url=v),TICKET,BODY,100)
    def test_pin_and_ticket_format(self):
        with self.assertRaisesRegex(Denied,"PIN"):
            shell_command(ROUTE,TICKET,dict(BODY,bootstrap_sha="0"*64),100)
        with self.assertRaisesRegex(Denied,"TICKET_FORMAT"):
            shell_command(ROUTE,"invalid;command",BODY,100)
    def test_single_consume_across_concurrent_requests(self):
        store=FixtureStore()
        def f(_):
            try: return redeem_once(store,TICKET,99)
            except Denied: return "denied"
        with ThreadPoolExecutor(8) as pool:
            result=list(pool.map(f,range(16)))
        self.assertEqual(result.count("synthetic-sealed-envelope"),1)
        self.assertEqual(result.count("denied"),15)
    def test_expired_ticket(self):
        with self.assertRaisesRegex(Denied,"TICKET_EXPIRED_OR_USED"):
            redeem_once(FixtureStore(),TICKET,100)

if __name__=="__main__":
    unittest.main(verbosity=2)
