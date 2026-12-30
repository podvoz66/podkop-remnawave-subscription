"""Optional mount helper, fixed server paths, fail-closed to original app.

Admission file/credential are NOT created here. This helper may be installed
only with exact preimage pin and independently approved ingress/owner display.
"""
import json
import os
import re
import stat
from pathlib import Path
from redemption_backend import DurableStore, RedemptionGate, REDEEM_PATH

ADMISSION_FILE = Path("/etc/podvoz66-mcp/router-delivery-admission.json")
STATE_DB = Path("/var/lib/podvoz66-execute/router-delivery/tickets.sqlite3")
CREDENTIAL_NAME = "router-delivery-aes-key"


def read_admission(path=ADMISSION_FILE):
    try:
        # Open no-follow and check actual fd, not path metadata only.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as handle:
            st = os.fstat(handle.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022 or st.st_size > 2048:
                return None
            raw = handle.read(2049)
        if len(raw) > 2048:
            return None
        cfg = json.loads(raw)
        if type(cfg) is not dict or set(cfg) != {
            "enabled","redeem_path","subscription_host","owner_display_verified","https_route_verified"
        }:
            return None
        if not (cfg["enabled"] is True and cfg["owner_display_verified"] is True
                and cfg["https_route_verified"] is True and cfg["redeem_path"] == REDEEM_PATH
                and type(cfg["subscription_host"]) is str
                and re.fullmatch(r"[a-z0-9.-]{3,253}",cfg["subscription_host"])):
            return None
        return cfg
    except Exception:
        return None


def load_key(credentials):
    fd = os.open(Path(credentials) / CREDENTIAL_NAME, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd,"rb") as f:
        st=os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid not in (0,os.geteuid()) or st.st_mode & 0o077 or st.st_size != 32:
            raise ValueError("DELIVERY_KEY_UNAVAILABLE")
        key=f.read(33)
    if len(key)!=32:
        raise ValueError("DELIVERY_KEY_UNAVAILABLE")
    return key


def mount_if_admitted(original, credentials):
    """Existing service caller passes its own credential directory only.
    Missing/changed admission, state or credential leaves original untouched.
    Returned store is exposed only internally to the trusted issuer, not MCP.
    """
    cfg=read_admission()
    if cfg is None:
        return original, None
    try:
        store=DurableStore(STATE_DB,load_key(credentials),cfg["subscription_host"])
    except Exception:
        return original, None
    return RedemptionGate(original,store,lambda:read_admission()==cfg),store
