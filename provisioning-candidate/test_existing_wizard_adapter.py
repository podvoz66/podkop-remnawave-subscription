import unittest
from dataclasses import replace
from provisioning_contract import *
from existing_wizard_adapter import *
from test_provisioning_contract import REQ, POLICY, NOW, Fixture

class ReuseTests(unittest.TestCase):
    def setUp(self):
        self.body, self.digest = plan(REQ, replace(POLICY, bootstrap_sha=BOOTSTRAP_SHA256), NOW)
        self.user = Fixture().response()["response"]
        self.user["id"] = 42
        self.kw = dict(verified_digest=self.digest, approved_digest=self.digest,
            effective_tag=REQ["tag"], effective_ttl=REQ["key_seconds"],
            effective_preauthorized=True, preauthorization_approved=True,
            secure_delivery_ready=True, admitted_runtime_contract=True,
            native_key_grant=lambda *a: True)
        self.key = dict(deviceName=REQ["username"],tailscaleAuthKey="fixture-not-real",
            tailscaleTag=REQ["tag"],expiresInSeconds=REQ["key_seconds"],
            expiresAt="2026-12-30T00:05:00Z",reusable=False,ephemeral=False,preauthorized=True)

    def test_existing_stage(self):
        payload, digest = staged_create(self.body,1001,1000)
        self.assertEqual(payload["resource"],"subscriptions")
        self.assertEqual(payload["identity"], {"username":REQ["username"]})
        self.assertEqual(payload["payload"]["activeInternalSquads"],[REQ["squad"]])
        self.assertEqual(len(digest),64)
        self.assertEqual(user_readback_path(self.body),"/api/users/by-username/new-router")
        with self.assertRaisesRegex(Denied,"STAGE_EXPIRY"):
            staged_create(self.body,999,1000)

    def test_normalized_existing_user_response(self):
        self.assertIsInstance(self.user["activeInternalSquads"][0],dict)
        self.assertEqual(verify_existing_user(self.user,self.body)[0],42)
        with self.assertRaisesRegex(Denied,"USER_ID"):
            verify_existing_user(dict(self.user,id=True),self.body)

    def test_fixed_wizard_projection(self):
        self.assertEqual(wizard_key_projection(self.user,self.body,**self.kw),
                         {"userId":42,"deviceName":"new-router"})
        self.assertEqual(WIZARD_KEY_PATH,"/api/router-provisioning/tailscale/auth-key")

    def test_preflight_missing(self):
        cases=[("secure_delivery_ready",False,"DELIVERY_UNAVAILABLE"),
            ("admitted_runtime_contract",False,"CONTRACT"),
            ("effective_tag","tag:other","WIZARD_POLICY"),
            ("effective_ttl",604800,"WIZARD_POLICY"),
            ("preauthorization_approved",False,"PREAUTHORIZED"),
            ("native_key_grant",lambda *a:False,"NATIVE_GRANT"),
            ("verified_digest","0"*64,"DIGEST")]
        for k,v,err in cases:
            with self.subTest(k=k):
                with self.assertRaisesRegex(Denied,err):
                    wizard_key_projection(self.user,self.body,**dict(self.kw,**{k:v}))

    def test_response_schema(self):
        self.assertEqual(verify_wizard_key(self.key,self.body,NOW),"fixture-not-real")
        for field,bad in (("tailscaleTag","tag:other"),("expiresInSeconds",604800),
                          ("preauthorized",False),("reusable",True),("ephemeral",True),
                          ("expiresAt",NOW),("tailscaleAuthKey","")):
            with self.subTest(field=field):
                with self.assertRaisesRegex(Denied,"KEY_RESPONSE"):
                    verify_wizard_key(dict(self.key,**{field:bad}),self.body,NOW)

if __name__=="__main__":
    unittest.main(verbosity=2)
