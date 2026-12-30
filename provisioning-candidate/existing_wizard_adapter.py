"""Source-only projections for existing Cloud Execute and deployed Router Wizard.

No provider calls, credentials, protected store access or HTTP ingress. The
existing authorized stage/apply path remains the sole user writer.
"""
from datetime import timedelta
import hashlib
import json
from urllib.parse import quote
from provisioning_contract import Denied, deny, iso, exact_user_projection, user_body, digest as plan_digest

LIVE_REMNAWAVE_SHA256 = "05e3fbde8a1bf31e4eae125fcb9608be0fb7330bc2afcffb1e284d4fd6135048"
BOOTSTRAP_SHA256 = "20c90df895d5eeff3a6d6a5911f051f2a9b2ae401a2bfcd1015b600cca986d72"
CREATE_USER_PATH = "/api/users"
WIZARD_KEY_PATH = "/api/router-provisioning/tailscale/auth-key"


def staged_create(body, stage_expiry, now_seconds):
    """Owner stages this projection outside MCP; never grants on its own."""
    if type(stage_expiry) is not int or type(now_seconds) is not int or not now_seconds < stage_expiry <= now_seconds + 3600:
        deny("STAGE_EXPIRY")
    if body["bootstrap_sha"] != BOOTSTRAP_SHA256:
        deny("PIN")
    request = {"resource": "subscriptions", "action": "create",
               "identity": {"username": body["username"]}, "expires_at": stage_expiry,
               "payload": user_body(body)}
    # Exact canonicalization of the byte-matched existing remnawave.py.
    digest = hashlib.sha256(json.dumps(request, sort_keys=True,
        separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    return request, digest


def user_readback_path(body):
    return CREATE_USER_PATH + "/by-username/" + quote(body["username"], safe="")


def verify_existing_user(raw_unwrapped, body):
    """Normalize exact live Cloud Execute request() shape; secrets internal."""
    subscription = exact_user_projection({"response": raw_unwrapped}, body)
    user_id = raw_unwrapped.get("id")
    if type(user_id) is not int or user_id < 1:
        deny("USER_ID")
    return user_id, subscription


def wizard_key_projection(raw_unwrapped, body, *, verified_digest, approved_digest,
                           effective_tag, effective_ttl, effective_preauthorized,
                           preauthorization_approved, secure_delivery_ready,
                           admitted_runtime_contract, native_key_grant):
    """Returns exact POST body only after all trusted preconditions match.
    Gates are supplied by server-side adapters, never raw MCP request flags.
    """
    if type(approved_digest) is not str or verified_digest != approved_digest or plan_digest(body) != approved_digest:
        deny("DIGEST")
    if admitted_runtime_contract is not True:
        deny("CONTRACT")
    if secure_delivery_ready is not True:
        deny("DELIVERY_UNAVAILABLE")
    if effective_tag != body["tag"] or type(effective_ttl) is not int or effective_ttl != body["key_seconds"]:
        deny("WIZARD_POLICY")
    # Existing custom route always returns preauthorized:true. Never silently
    # broaden an approved key policy or try another endpoint upon mismatch.
    if effective_preauthorized is not True or preauthorization_approved is not True:
        deny("PREAUTHORIZED")
    user_id, _subscription = verify_existing_user(raw_unwrapped, body)
    if not native_key_grant(approved_digest, user_id, effective_tag, effective_ttl, True):
        deny("NATIVE_GRANT")
    return {"userId": user_id, "deviceName": body["username"]}


def verify_wizard_key(raw_unwrapped, body, now):
    """Internal protection after issuance, not substitute for prewrite gates."""
    if type(raw_unwrapped) is not dict or set(raw_unwrapped) != {
        "deviceName", "tailscaleAuthKey", "tailscaleTag", "expiresInSeconds",
        "expiresAt", "reusable", "ephemeral", "preauthorized"
    }:
        deny("KEY_RESPONSE")
    if (raw_unwrapped["deviceName"] != body["username"]
            or raw_unwrapped["tailscaleTag"] != body["tag"]
            or type(raw_unwrapped["expiresInSeconds"]) is not int
            or raw_unwrapped["expiresInSeconds"] != body["key_seconds"]
            or raw_unwrapped["reusable"] is not False
            or raw_unwrapped["ephemeral"] is not False
            or raw_unwrapped["preauthorized"] is not True):
        deny("KEY_RESPONSE")
    expiry = iso(raw_unwrapped["expiresAt"])
    if not iso(now) < expiry <= iso(now) + timedelta(seconds=body["key_seconds"] + 5):
        deny("KEY_RESPONSE")
    key = raw_unwrapped["tailscaleAuthKey"]
    if type(key) is not str or not key or any(c.isspace() for c in key):
        deny("KEY_RESPONSE")
    return key  # never serialize this projection to MCP or GitHub
