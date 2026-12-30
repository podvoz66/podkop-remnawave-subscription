"""Source-only owner delivery contract. No listener, provider call or secrets store.

The existing authenticated owner UI may show the output ONLY after an admitted
atomic one-use redemption surface is proven. Not an MCP tool or live command.
"""
import hashlib
import hmac
import re
import shlex
from dataclasses import dataclass
from urllib.parse import urlsplit
from provisioning_contract import deny
from existing_wizard_adapter import BOOTSTRAP_SHA256

BOOTSTRAP_URL = "https://bootstrap.adeptpro.online/openwrt/v1/bootstrap.sh"


@dataclass(frozen=True)
class DeliveryRoute:
    # Trusted server-side values, not caller arguments.
    redeem_url: str
    subscription_host: str
    owner_only_display: bool
    secure_atomic_consume: bool
    no_secret_logs: bool
    reachable_from_fresh_router: bool


def validate_route(route):
    if not isinstance(route, DeliveryRoute) or not all(v is True for v in (
        route.owner_only_display, route.secure_atomic_consume, route.no_secret_logs,
        route.reachable_from_fresh_router
    )):
        deny("DELIVERY_UNAVAILABLE")
    try:
        split = urlsplit(route.redeem_url)
        valid = (split.scheme == "https" and bool(split.hostname) and bool(re.fullmatch(r"[a-z0-9.-]{3,253}", split.hostname))
                 and split.port in (None, 443) and split.username is None
                 and split.password is None and not split.fragment and not split.query
                 and bool(re.fullmatch(r"/[A-Za-z0-9/_-]+", split.path))
                 and bool(re.fullmatch(r"[a-z0-9.-]{3,253}", route.subscription_host)))
    except (ValueError, TypeError):
        deny("DELIVERY_ROUTE")
    if not valid:
        deny("DELIVERY_ROUTE")


def ticket_digest(ticket):
    if type(ticket) is not str or not re.fullmatch(r"[0-9a-f]{64}", ticket):
        deny("TICKET_FORMAT")
    return hashlib.sha256(ticket.encode("ascii")).hexdigest()


def redeem_once(store, ticket, now_seconds):
    """Fixed trusted store interface: atomically compare ticket hash, enforce
    deadline and unused marker, erase access, return sealed envelope once.
    No retry even if response lost. Store MUST implement atomic transaction;
    this function cannot confer ownership, TLS or secure persistence.
    """
    if type(now_seconds) is not int:
        deny("TIME")
    result = store.consume_if_valid(ticket_digest(ticket), now_seconds)
    if result is None:
        deny("TICKET_EXPIRED_OR_USED")
    return result


def shell_command(route, ticket, body, expires_epoch):
    """Generated only on protected owner screen. Ticket is a bearer until
    redeemed, never put output into MCP/LLM/GitHub. Long-lived URL/key absent.
    """
    validate_route(route)
    ticket_digest(ticket)
    if body["bootstrap_sha"] != BOOTSTRAP_SHA256:
        deny("PIN")
    if not re.fullmatch(r"[a-z0-9-]{3,36}", body["username"]):
        deny("IDENTITY")
    if type(expires_epoch) is not int or expires_epoch <= 0 or type(body["reboot"]) is not bool:
        deny("TIME")
    q = shlex.quote
    # curl is required for credential-bearing HTTPS; never use uclient-fetch
    # for the ticket. Public Bootstrap is downloaded/verified BEFORE consumption.
    script = f"""set -eu
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
[ "$(id -u)" = 0 ] || {{ echo 'Root required'; exit 1; }}
for c in curl sha256sum jsonfilter mktemp date grep wc; do command -v "$c" >/dev/null 2>&1 || {{ echo 'Required tool missing'; exit 1; }}; done
d=$(mktemp -d /tmp/adeptpro-provision.XXXXXX)
trap 'rm -rf "$d"' EXIT
trap 'exit 1' HUP INT TERM
[ "$(date +%s)" -lt {expires_epoch} ] || {{ echo 'Ticket expired'; exit 1; }}
curl -q --proto '=https' --max-redirs 0 --connect-timeout 10 --max-time 60 --max-filesize 262144 --fail --silent --show-error --output "$d/bootstrap.sh" {q(BOOTSTRAP_URL)}
printf '%s  %s\\n' {q(BOOTSTRAP_SHA256)} "$d/bootstrap.sh" | sha256sum -c - >/dev/null
# Feed bearer via stdin, not URL, argv, or environment. No redirects/retries.
# The one-time ticket itself was in the owner-displayed paste command and may
# therefore be in shell history until expiry; subscription/key never are.
http=$(printf 'ticket=%s' {q(ticket)} | curl -q --proto '=https' --max-redirs 0 --connect-timeout 10 --max-time 30 --max-filesize 16384 --fail --silent --show-error --request POST --header 'Content-Type: application/x-www-form-urlencoded' --data-binary @- --output "$d/envelope.json" --write-out '%{{http_code}}' {q(route.redeem_url)})
[ "$http" = 200 ] || {{ echo 'Redemption failed'; exit 1; }}
[ "$(wc -c < "$d/envelope.json")" -le 16384 ] || {{ echo 'Invalid envelope'; exit 1; }}
get() {{ jsonfilter -i "$d/envelope.json" -e "$1"; }}
[ "$(get '@.username')" = {q(body["username"])} ]
[ "$(get '@.bootstrapSha256')" = {q(BOOTSTRAP_SHA256)} ]
[ "$(get '@.expiresEpoch')" = {expires_epoch} ]
[ "$(date +%s)" -lt {expires_epoch} ]
[ "$(get '@.rebootAfter')" = {int(body["reboot"])} ]
sub=$(get '@.subscriptionUrl')
case "$sub" in https://{route.subscription_host}/*) ;; *) echo 'Invalid subscription'; exit 1;; esac
if [ -z "$sub" ] || printf '%s' "$sub" | grep -q '[[:space:][:cntrl:]]'; then echo 'Invalid subscription'; exit 1; fi
key=$(get '@.tailscaleAuthKey')
if [ -z "$key" ] || printf '%s' "$key" | grep -q '[[:space:][:cntrl:]]'; then echo 'Invalid key'; exit 1; fi
printf '%s' "$key" > "$d/tailscale.key"
chmod 600 "$d/tailscale.key"
unset key
rm -f "$d/envelope.json"
INTERACTIVE=0 ROUTER_NAME={q(body["username"])} TAILSCALE_AUTHKEY="file:$d/tailscale.key" SUB_URL="$sub" REBOOT_AFTER={int(body["reboot"])} sh "$d/bootstrap.sh"
"""
    return "sh -c " + q(script)
