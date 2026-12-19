#!/bin/sh
set -eu
FILE="$1"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
for fn in tailscale_existing_identity run_tailscale_up wait_tailscale_online write_subscription_config; do
  eval "$(sed -n "/^$fn() {$/,/^}$/p" "$FILE")"
done
step() { :; }; info() { :; }; warn() { :; }; err() { :; }
is_dry_run() { return 1; }
mask_url() { echo masked; }
sleep() { :; }
tailscale_diagnostics() { :; }
TAILSCALE_AUTHKEY=tskey-SYNTHETIC-TEST
TAILSCALE_HOSTNAME_SAFE=model-router
tailscale() {
  case "$1 $2" in
    'status --json') printf '%s\n' "$BACKEND" ;;
    'ip -4') echo 100.64.0.10 ;;
    up*) echo called >> "$work/up"; echo "$TAILSCALE_AUTHKEY"; ;;
    *) return 1 ;;
  esac
}
jsonfilter() {
  val="$(cat)"
  case "$2" in
    '@.BackendState') printf '%s\n' "$val" ;;
    '@.Self.Online') [ "$val" = Running ] && echo true || echo false ;;
    *) return 1 ;;
  esac
}
BACKEND=NeedsLogin
out="$(run_tailscale_up)"
[ "$(wc -l < "$work/up" | tr -d ' ')" = 1 ]
case "$out" in *tskey-SYNTHETIC-TEST*) exit 1 ;; esac
echo NEW_AUTH_AND_MASKING=PASS
BACKEND=Running
run_tailscale_up >/dev/null
[ "$(wc -l < "$work/up" | tr -d ' ')" = 1 ]
wait_tailscale_online >/dev/null
echo REPEAT_NO_REAUTH=PASS
BACKEND=Starting
if run_tailscale_up >/dev/null; then exit 1; fi
[ "$(wc -l < "$work/up" | tr -d ' ')" = 1 ]
echo UNCERTAIN_NO_REAUTH=PASS
APP_DIR="$work/config"
CONF="$APP_DIR/subscription.conf"
SUB_URL=https://example.invalid/synthetic
SUBSCRIPTION_SOURCE=new
write_subscription_config
grep -Fq "$SUB_URL" "$CONF"
before="$(cksum "$CONF")"
SUBSCRIPTION_SOURCE=existing
write_subscription_config
[ "$before" = "$(cksum "$CONF")" ]
echo SUBSCRIPTION_CONFIG_PRESERVATION=PASS
