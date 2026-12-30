"""Source-only provisioning state machine; not a deployed MCP or delivery service."""
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
from hmac import compare_digest
from uuid import UUID
from urllib.parse import urlsplit

class Denied(ValueError):
    """Fixed error codes, never provider errors or secret values."""

def deny(code):
    raise Denied(code)

def exact_keys(o, keys):
    if type(o) is not dict or set(o) != set(keys):
        deny("SCHEMA")

def iso(s):
    if type(s) is not str:
        deny("TIME")
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        deny("TIME")
    if dt.tzinfo is None or dt.utcoffset() != timezone.utc.utcoffset(dt):
        deny("TIME")
    return dt

def digest(o):
    return sha256(json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()

def uuid(s):
    if type(s) is not str:
        deny("SQUAD")
    try:
        return str(UUID(s)) == s
    except ValueError:
        return False

@dataclass(frozen=True)
class Policy:
    # IDs and versions supplied only by trusted server config after live contract admission.
    contract: str
    bootstrap_sha: str
    squads: frozenset
    tags: frozenset
    max_traffic_bytes: int
    max_sub_days: int
    max_key_seconds: int
    policy_revision: str
    subscription_host: str

def plan(req, policy, now):
    exact_keys(req, ("request_id", "username", "squad", "tag", "expires", "traffic_bytes", "key_seconds", "reboot"))
    if not isinstance(policy, Policy) or policy.contract not in {"3.4.2", "3.4.17"}:
        deny("CONTRACT")
    if not re.fullmatch(r"[a-f0-9]{64}", policy.bootstrap_sha):
        deny("PIN")
    if not re.fullmatch(r"[a-z0-9.-]{3,253}", policy.subscription_host):
        deny("SUB_HOST")
    if not re.fullmatch(r"[a-f0-9]{64}", policy.policy_revision):
        deny("POLICY")
    for f, pattern in (("request_id", r"[a-f0-9]{32}"), ("username", r"[a-z0-9-]{3,36}")):
        if type(req[f]) is not str or not re.fullmatch(pattern, req[f]):
            deny("IDENTITY")
    if not uuid(req["squad"]) or req["squad"] not in policy.squads:
        deny("SQUAD")
    if type(req["tag"]) is not str or req["tag"] not in policy.tags or not re.fullmatch(r"tag:[a-z0-9-]{1,63}", req["tag"]):
        deny("TAG")
    delta = (iso(req["expires"]) - iso(now)).total_seconds()
    if not 0 < delta <= policy.max_sub_days * 86400:
        deny("EXPIRY")
    if type(req["traffic_bytes"]) is not int or not 1 <= req["traffic_bytes"] <= policy.max_traffic_bytes:
        deny("TRAFFIC")
    if type(req["key_seconds"]) is not int or not 60 <= req["key_seconds"] <= policy.max_key_seconds:
        deny("KEY_LIFETIME")
    if type(req["reboot"]) is not bool:
        deny("REBOOT")
    # Bind approval to exact request, adapter contract and policy revision.
    body = dict(req, contract=policy.contract, bootstrap_sha=policy.bootstrap_sha, policy_revision=policy.policy_revision, subscription_host=policy.subscription_host)
    return body, digest(body)

def user_body(plan_body):
    return dict(username=plan_body["username"], status="ACTIVE", expireAt=plan_body["expires"],
                trafficLimitBytes=plan_body["traffic_bytes"], trafficLimitStrategy="NO_RESET",
                activeInternalSquads=[plan_body["squad"]],
                description="router-provision:" + plan_body["request_id"])

def key_body(plan_body):
    return {"capabilities": {"devices": {"create": {
        "reusable": False, "ephemeral": False, "preauthorized": False, "tags": [plan_body["tag"]]
    }}}, "expirySeconds": plan_body["key_seconds"],
        "description": "router-provision:" + plan_body["request_id"]}

@dataclass(frozen=True)
class Record:
    request_id: str
    digest: str
    state: str = "APPROVED"
    revision: int = 0

def safe_status(record):
    return {"request_id": record.request_id, "digest": record.digest,
            "state": record.state, "revision": record.revision}

# The production store must implement durable, serialized, atomic CAS and all
# external callers must honor it. Fixtures provide in-memory CAS only.
NEXT = {
    ("APPROVED", "begin_user"): "USER_INFLIGHT",
    ("USER_INFLIGHT", "confirmed"): "USER_CONFIRMED",
    ("USER_INFLIGHT", "uncertain"): "USER_UNCERTAIN",
    ("USER_UNCERTAIN", "verified_exact_user"): "USER_CONFIRMED",
    ("USER_CONFIRMED", "begin_key"): "KEY_INFLIGHT",
    ("KEY_INFLIGHT", "confirmed"): "KEY_CONFIRMED",
    ("KEY_INFLIGHT", "uncertain"): "KEY_UNCERTAIN",
    # KEY_UNCERTAIN intentionally cannot be retried: key secret cannot be read back.
    ("KEY_CONFIRMED", "begin_delivery"): "DELIVERY_INFLIGHT",
    ("DELIVERY_INFLIGHT", "confirmed"): "DELIVERY_READY",
    ("DELIVERY_INFLIGHT", "uncertain"): "DELIVERY_UNCERTAIN",
    ("DELIVERY_UNCERTAIN", "verified_existing_delivery"): "DELIVERY_READY",
    ("DELIVERY_READY", "redeemed"): "DELIVERY_REDEEMED",
    ("DELIVERY_READY", "expired"): "DELIVERY_EXPIRED",
    ("DELIVERY_REDEEMED", "accepted"): "ACCEPTED",
}

def transition(record, event, expected_revision):
    if type(expected_revision) is not int or expected_revision != record.revision:
        deny("STALE")
    if (record.state, event) not in NEXT:
        deny("STATE")
    return replace(record, state=NEXT[record.state, event], revision=record.revision + 1)

def admit(req, policy, now, approved_digest, native_verifier):
    """Trusted verifier consumes real native grant, never a caller bool."""
    body, computed = plan(req, policy, now)
    if type(approved_digest) is not str or not compare_digest(approved_digest, computed):
        deny("DIGEST")
    if not native_verifier(computed, req["request_id"]):
        deny("NATIVE_GRANT")
    return Record(req["request_id"], computed), body

def exact_user_projection(response, body):
    """Validate exact admitted create/get response. No logging of raw fields."""
    try:
        u = response["response"]
        actual_squads = [s["uuid"] for s in u["activeInternalSquads"]]
        expected = user_body(body)
        fields_ok = (u["username"] == expected["username"]
                     and u["description"] == expected["description"]
                     and u["status"] == "ACTIVE"
                     and type(u["trafficLimitBytes"]) is int
                     and u["trafficLimitBytes"] == expected["trafficLimitBytes"]
                     and u["trafficLimitStrategy"] == "NO_RESET"
                     and iso(u["expireAt"]) == iso(expected["expireAt"])
                     and actual_squads == expected["activeInternalSquads"])
        subscription = u["subscriptionUrl"]
    except (TypeError, KeyError, Denied):
        deny("USER_RESPONSE")
    if not fields_ok or type(subscription) is not str or not subscription.startswith("https://") or any(c.isspace() for c in subscription):
        deny("USER_RESPONSE")
    try:
        split = urlsplit(subscription)
        matches = (split.scheme == "https" and split.hostname == body["subscription_host"]
                   and split.port in (None, 443) and split.username is None and split.password is None
                   and split.fragment == "" and split.path.startswith("/") and split.path != "/")
    except ValueError:
        deny("USER_RESPONSE")
    if not matches:
        deny("USER_RESPONSE")
    # Secret remains in approved backend adapter; not in Record or MCP response.
    return subscription

def delivery_guard(*, owner_ok, scope_ok, tls_ok, bootstrap_pin, expected_pin, now_seconds, expires_seconds, consumed):
    # This guard does NOT authenticate clients or implement atomic redemption.
    # An admitted delivery store atomically consumes after a successful check.
    if owner_ok is not True or scope_ok is not True or tls_ok is not True:
        deny("DELIVERY_AUTH")
    if type(bootstrap_pin) is not str or not compare_digest(bootstrap_pin, expected_pin):
        deny("PIN")
    if type(now_seconds) is not int or type(expires_seconds) is not int or now_seconds >= expires_seconds:
        deny("DELIVERY_EXPIRED")
    if consumed is not False:
        deny("DELIVERY_REPLAY")
    return True
