import unittest
from dataclasses import replace
# Test fixture uses direct local imports when run as a separate file.
from provisioning_contract import *

NOW = "2026-12-30T00:00:00Z"
SQUAD = "00000000-0000-4000-8000-000000000001"
POLICY = Policy("3.4.2", "a"*64, frozenset([SQUAD]), frozenset(["tag:router"]), 1000000, 30, 600, "b"*64, "sub.example.invalid")
REQ = dict(request_id="1"*32, username="new-router", squad=SQUAD, tag="tag:router",
           expires="2027-01-02T00:00:00Z", traffic_bytes=1000, key_seconds=300, reboot=False)

class Store:
    def __init__(self):
        self.rows = {}
    def put(self, row):
        if row.request_id in self.rows:
            deny("DUPLICATE")
        self.rows[row.request_id] = row
    def cas(self, row, event):
        current = self.rows[row.request_id]
        if current != row:
            deny("STALE")
        updated = transition(current, event, row.revision)
        self.rows[row.request_id] = updated
        return updated

class Fixture:
    """Sequential fake external APIs and atomic-in-process delivery only."""
    def __init__(self):
        self.store = Store()
        self.body, self.hash = plan(REQ, POLICY, NOW)
        self.grants = {self.hash}
        self.calls = []
        self.secret = None
        self.consumed = False
    def grant(self, d, request_id):
        if d not in self.grants:
            return False
        self.grants.remove(d)
        return request_id == REQ["request_id"]
    def init(self):
        row, self.body = admit(REQ, POLICY, NOW, self.hash, self.grant)
        self.store.put(row)
        return row
    def response(self, **kw):
        data = user_body(self.body)
        data["activeInternalSquads"] = [{"uuid": SQUAD}]
        data["subscriptionUrl"] = "https://sub.example.invalid/synthetic"
        data.update(kw)
        return {"response": data}
    def user(self, row, timeout=False):
        row = self.store.cas(row, "begin_user")
        self.calls.append("create_user")
        if timeout:
            return self.store.cas(row, "uncertain")
        self.secret = exact_user_projection(self.response(), self.body)
        return self.store.cas(row, "confirmed")
    def reconcile_user(self, row, **kw):
        self.secret = exact_user_projection(self.response(**kw), self.body)
        return self.store.cas(row, "verified_exact_user")
    def key(self, row, timeout=False):
        row = self.store.cas(row, "begin_key")
        self.calls.append("create_key")
        if timeout:
            return self.store.cas(row, "uncertain")
        self.secret = ("fixture-not-a-real-key", self.secret)
        return self.store.cas(row, "confirmed")
    def delivery(self, row, timeout=False):
        row = self.store.cas(row, "begin_delivery")
        self.calls.append("delivery")
        return self.store.cas(row, "uncertain" if timeout else "confirmed")
    def redeem(self, row, owner=True, now=1, pin=None):
        delivery_guard(owner_ok=owner, scope_ok=True, tls_ok=True,
                       bootstrap_pin=pin or POLICY.bootstrap_sha, expected_pin=POLICY.bootstrap_sha,
                       now_seconds=now, expires_seconds=10, consumed=self.consumed)
        out = self.store.cas(row, "redeemed")
        self.consumed = True
        self.secret = None
        return out

class Tests(unittest.TestCase):
    def assert_denied(self, code, fn, *args, **kw):
        with self.assertRaisesRegex(Denied, "^"+code+"$"):
            fn(*args, **kw)
    def test_exact_contract_pin(self):
        one, a = plan(REQ, POLICY, NOW)
        two, b = plan(REQ, replace(POLICY, contract="3.4.17"), NOW)
        self.assertNotEqual(a,b); self.assertEqual(user_body(one),user_body(two))
        self.assert_denied("CONTRACT", plan, REQ, replace(POLICY,contract="3.4.18"), NOW)
    def test_unknown_field(self):
        self.assert_denied("SCHEMA", plan, dict(REQ, command="no"), POLICY, NOW)
    def test_scope_and_identity(self):
        for key,value,err in (("tag","tag:other","TAG"),("squad","00000000-0000-4000-8000-000000000002","SQUAD"),
                ("username","abc;id","IDENTITY"),("traffic_bytes",0,"TRAFFIC"),("traffic_bytes",True,"TRAFFIC"),
                ("expires",NOW,"EXPIRY"),("key_seconds",601,"KEY_LIFETIME"),("reboot",1,"REBOOT")):
            with self.subTest(key=key):
                self.assert_denied(err, plan, dict(REQ, **{key:value}), POLICY, NOW)
    def test_approval_and_drift(self):
        f=Fixture()
        self.assert_denied("DIGEST", admit, dict(REQ,reboot=True), POLICY,NOW,f.hash,f.grant)
        self.assert_denied("NATIVE_GRANT",admit,REQ,POLICY,NOW,f.hash,lambda d,r:False)
        f.init()
        self.assert_denied("NATIVE_GRANT",admit,REQ,POLICY,NOW,f.hash,f.grant)
    def test_new_user_create_schema(self):
        f=Fixture(); b=user_body(f.body)
        self.assertEqual(set(b),{"username","status","expireAt","trafficLimitBytes","trafficLimitStrategy","activeInternalSquads","description"})
        self.assertEqual(b["description"],"router-provision:"+REQ["request_id"])
    def test_key_scope(self):
        f=Fixture(); b=key_body(f.body); c=b["capabilities"]["devices"]["create"]
        self.assertEqual(c,dict(reusable=False,ephemeral=False,preauthorized=False,tags=["tag:router"]))
        self.assertEqual(b["expirySeconds"],300)
    def test_projection_denials(self):
        f=Fixture()
        for kw in (dict(username="other"),dict(description="other"),dict(status="DISABLED"),dict(expireAt=NOW),
                   dict(activeInternalSquads=[]),dict(trafficLimitStrategy="DAY"),dict(trafficLimitBytes=1),
                   dict(subscriptionUrl="http://sub.example.invalid/x"),dict(subscriptionUrl="https://else.invalid/x"),
                   dict(subscriptionUrl="https://sub.example.invalid@evil.invalid/x"),dict(subscriptionUrl="https://sub.example.invalid:444/x")):
            self.assert_denied("USER_RESPONSE",exact_user_projection,f.response(**kw),f.body)
    def test_success_and_secret_free_status(self):
        f=Fixture(); row=f.init()
        row=f.user(row); row=f.key(row); row=f.delivery(row); row=f.redeem(row)
        row=f.store.cas(row,"accepted")
        self.assertEqual(row.state,"ACCEPTED"); self.assertEqual(f.calls,["create_user","create_key","delivery"])
        self.assertEqual(set(safe_status(row)),{"request_id","digest","state","revision"})
        self.assertNotIn("synthetic",str(safe_status(row))); self.assertIsNone(f.secret)
    def test_duplicate_and_cas(self):
        f=Fixture(); row=f.init(); self.assert_denied("DUPLICATE",f.store.put,row)
        new=f.user(row)
        self.assert_denied("STALE",f.user,row)
        self.assertEqual(f.calls,["create_user"])
        self.assert_denied("STATE",f.user,new)
    def test_user_timeout_reconcile_exact_only(self):
        f=Fixture(); row=f.user(f.init(),timeout=True)
        self.assert_denied("STATE",f.user,row)
        self.assert_denied("USER_RESPONSE",f.reconcile_user,row,description="other")
        row=f.reconcile_user(row);self.assertEqual(row.state,"USER_CONFIRMED")
        self.assertEqual(f.calls,["create_user"])
    def test_crash_inflight_never_replay(self):
        f=Fixture(); row=f.store.cas(f.init(),"begin_user")
        self.assert_denied("STATE",f.user,row)
        row=f.store.cas(row,"uncertain"); self.assertEqual(row.state,"USER_UNCERTAIN")
    def test_key_timeout_no_second_key(self):
        f=Fixture();row=f.key(f.user(f.init()),timeout=True)
        self.assertEqual(row.state,"KEY_UNCERTAIN")
        self.assert_denied("STATE",f.key,row)
        self.assert_denied("STATE",f.delivery,row)
        self.assertEqual(f.calls,["create_user","create_key"])
    def test_delivery_timeout_only_reconcile(self):
        f=Fixture();row=f.delivery(f.key(f.user(f.init())),timeout=True)
        self.assert_denied("STATE",f.delivery,row)
        row=f.store.cas(row,"verified_existing_delivery")
        self.assertEqual(row.state,"DELIVERY_READY")
        self.assertEqual(f.calls.count("delivery"),1)
    def test_delivery_single_use_expiry_owner_pin(self):
        f=Fixture();row=f.delivery(f.key(f.user(f.init())))
        self.assert_denied("DELIVERY_AUTH",f.redeem,row,owner=False)
        self.assert_denied("DELIVERY_EXPIRED",f.redeem,row,now=10)
        self.assert_denied("PIN",f.redeem,row,pin="x"*64)
        self.assertEqual(f.redeem(row).state,"DELIVERY_REDEEMED")
        self.assert_denied("DELIVERY_REPLAY",f.redeem,row)

if __name__=="__main__":
    unittest.main(verbosity=2)
