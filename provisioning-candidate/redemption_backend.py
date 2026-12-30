"""Source-only durable one-use delivery backend for existing loopback ASGI.

No daemon, listener, network calls or MCP owner API; mount only after exact
approved HTTPS route, trusted owner issue/display and service credential.
"""
import asyncio
import hashlib
import json
import os
import re
from urllib.parse import urlsplit
import secrets
import sqlite3
import stat
import time
from pathlib import Path
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from delivery_contract import ticket_digest
from existing_wizard_adapter import BOOTSTRAP_SHA256
from provisioning_contract import deny

MAX_ENVELOPE = 16384
MAX_TTL = 600
MAX_PENDING = 64
REDEEM_PATH = "/router-provisioning/redeem"

class DurableStore:
    """Only ciphertext/nonce, SHA256 ticket hash and expiry reach SQLite.

    Precondition: dedicated private service-owned subdirectory of existing
    StateDirectory, root provisioned; key supplied by separate admitted
    systemd credential. No default key or implicit arbitrary path.
    """
    def __init__(self, path, key, subscription_host):
        self.path = Path(path)
        if not isinstance(key, bytes) or len(key) != 32:
            deny("SEAL_KEY")
        self.seal = AESGCM(key)
        if type(subscription_host) is not str or not re.fullmatch(r"[a-z0-9.-]{3,253}",subscription_host):
            deny("DELIVERY_ROUTE")
        self.subscription_host = subscription_host
        st = self.path.parent.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o700:
            deny("STATE_DIR")
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
        self._check_file()
        con = self._connect()
        try:
            con.execute("""CREATE TABLE IF NOT EXISTS tickets(
               digest TEXT PRIMARY KEY NOT NULL, expires INTEGER NOT NULL,
               nonce BLOB NOT NULL, sealed BLOB NOT NULL)""")
            con.execute("""CREATE TABLE IF NOT EXISTS issued(
               operation_digest TEXT PRIMARY KEY NOT NULL, expires INTEGER NOT NULL)""")
        finally:
            con.close()

    def _check_file(self):
        st = self.path.lstat()
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid()
                or stat.S_IMODE(st.st_mode) != 0o600 or st.st_nlink != 1):
            deny("STATE_FILE")

    def _connect(self):
        self._check_file()
        con = sqlite3.connect(self.path, timeout=2, isolation_level=None)
        con.execute("PRAGMA journal_mode=DELETE")
        con.execute("PRAGMA synchronous=FULL")
        con.execute("PRAGMA secure_delete=ON")
        return con

    @staticmethod
    def _aad(digest, expires):
        return ("podvoz-router-delivery-v1:" + digest + ":" + str(expires)).encode("ascii")

    def issue(self, envelope, expires, now, *, operation_digest, protected_owner_display, native_delivery_verifier):
        # Supplied solely by trusted authenticated issuing adapter, never MCP args.
        if protected_owner_display is not True:
            deny("DELIVERY_UNAVAILABLE")
        if type(now) is not int or type(expires) is not int or not now < expires <= now + MAX_TTL:
            deny("DELIVERY_EXPIRY")
        if type(envelope) is not dict or set(envelope) != {
            "username", "bootstrapSha256", "expiresEpoch", "rebootAfter", "subscriptionUrl", "tailscaleAuthKey"
        } or type(envelope["expiresEpoch"]) is not int or envelope["expiresEpoch"] != expires:
            deny("ENVELOPE")
        if (type(operation_digest) is not str or not re.fullmatch(r"[a-f0-9]{64}", operation_digest)
                or type(envelope["username"]) is not str or not re.fullmatch(r"[a-z0-9-]{3,36}", envelope["username"])
                or envelope["bootstrapSha256"] != BOOTSTRAP_SHA256
                or type(envelope["rebootAfter"]) is not int or envelope["rebootAfter"] not in (0,1)
                or type(envelope["tailscaleAuthKey"]) is not str or not envelope["tailscaleAuthKey"]
                or any(c.isspace() for c in envelope["tailscaleAuthKey"])
                or type(envelope["subscriptionUrl"]) is not str or any(c.isspace() for c in envelope["subscriptionUrl"])):
            deny("ENVELOPE")
        try:
            url = urlsplit(envelope["subscriptionUrl"])
            valid = (url.scheme == "https" and url.hostname == self.subscription_host and url.port in (None,443)
                     and not url.username and not url.password and not url.fragment and url.path.startswith("/") and url.path != "/")
        except ValueError:
            deny("ENVELOPE")
        if not valid:
            deny("ENVELOPE")
        raw = json.dumps(envelope, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")
        if len(raw) > MAX_ENVELOPE:
            deny("ENVELOPE")
        if not native_delivery_verifier(operation_digest, envelope["username"], envelope["bootstrapSha256"], expires):
            deny("NATIVE_GRANT")
        # No raw token persisted. Issuance must itself occur only once for
        # an authorized provisioning digest via the existing INFLIGHT CAS.
        ticket = secrets.token_hex(32)
        digest = ticket_digest(ticket)
        nonce = secrets.token_bytes(12)
        sealed = self.seal.encrypt(nonce, raw, self._aad(digest, expires))
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            con.execute("DELETE FROM tickets WHERE expires <= ?", (now,))
            if con.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] >= MAX_PENDING:
                deny("CAPACITY")
            try:
                con.execute("INSERT INTO issued VALUES(?,?)", (operation_digest, expires))
            except sqlite3.IntegrityError:
                deny("ALREADY_ISSUED")
            con.execute("INSERT INTO tickets VALUES(?,?,?,?)", (digest, expires, nonce, sealed))
            con.execute("COMMIT")
        except Exception:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
        finally:
            con.close()
        return ticket

    def consume_if_valid(self, digest, now):
        """Commit removal BEFORE decryption/response. Uncertain delivery
        is irrecoverable by replay; require explicit owner reconciliation.
        """
        if type(digest) is not str or len(digest) != 64 or type(now) is not int:
            return None
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT expires, nonce, sealed FROM tickets WHERE digest=?", (digest,)).fetchone()
            if row is not None:
                con.execute("DELETE FROM tickets WHERE digest=?", (digest,))
            con.execute("COMMIT")
        except Exception:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
        finally:
            con.close()
        if row is None or now >= row[0]:
            return None
        try:
            raw = self.seal.decrypt(row[1], row[2], self._aad(digest, row[0]))
            if len(raw) > MAX_ENVELOPE:
                return None
            return raw
        except Exception:
            # Do not log provider values, traceback, token or ciphertext.
            return None

class RedemptionGate:
    """ASGI wrapper, exact path only. Existing app, lifespan and auth unchanged
    for every other path. Loopback-only listener with explicit ingress admission.
    HTTP POST on token redemption path must be reachable before router VPN;
    not owner-bearer gateway auth bypass. The ticket is its sole credential.
    """
    def __init__(self, original, store, admitted, now=lambda: int(time.time())):
        self.original, self.store, self.admitted, self.now = original, store, admitted, now

    async def _reply(self, send, raw=None):
        headers = [(b"content-type", b"application/json"),
                   (b"cache-control", b"no-store, private"),
                   (b"pragma", b"no-cache"), (b"referrer-policy", b"no-referrer"),
                   (b"x-content-type-options", b"nosniff")]
        await send({"type":"http.response.start","status":200 if raw is not None else 404,"headers":headers})
        await send({"type":"http.response.body","body":raw if raw is not None else b'{"error":"unavailable"}'})

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("path") != REDEEM_PATH:
            return await self.original(scope, receive, send)
        # Admission is a trusted service-side check, not a forwarded header.
        try:
            if (self.admitted() is not True or scope.get("method") != "POST"
                    or scope.get("raw_path") != REDEEM_PATH.encode("ascii") or scope.get("query_string", b"")):
                return await self._reply(send)
            headers = scope.get("headers", [])
            types = [v for k,v in headers if k.lower() == b"content-type"]
            lengths = [v for k,v in headers if k.lower() == b"content-length"]
            if types != [b"application/x-www-form-urlencoded"] or lengths != [b"71"]:
                return await self._reply(send)
            body = b""
            async with asyncio.timeout(3):
                for _ in range(16):
                    message = await receive()
                    if message.get("type") != "http.request":
                        return await self._reply(send)
                    body += message.get("body", b"")
                    if len(body) > 71:
                        return await self._reply(send)
                    if not message.get("more_body", False):
                        break
                else:
                    return await self._reply(send)
            if len(body) != 71 or not body.startswith(b"ticket="):
                return await self._reply(send)
            digest = ticket_digest(body[7:].decode("ascii"))
            raw = await asyncio.to_thread(self.store.consume_if_valid, digest, self.now())
        except Exception:
            return await self._reply(send)
        return await self._reply(send, raw)
