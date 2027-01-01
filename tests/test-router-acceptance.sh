#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export ADEPT_CANDIDATE="$tmp/conf" ADEPT_INPUT="$tmp/in" ADEPT_VALIDATE="$tmp/out"
echo "SUB_URL='https://example.invalid/s?x=1&y=2'" > "$tmp/conf"
check() {
  rm -f "$tmp/out"
  if sh scripts/update-podkop-from-remnawave.sh > "$tmp/log" 2>&1 && [ -s "$tmp/out" ]; then got=yes; else got=no; fi
  if [ "$got" != "$1" ]; then cat "$tmp/log"; exit 1; fi
}
printf 'vless://test@proxy.invalid:443#manual\r\nhy2://test@proxy.invalid:8443\r\n' > "$tmp/in"
check yes
base64 "$tmp/in" > "$tmp/b64"; mv "$tmp/b64" "$tmp/in"
check yes
for record in '' '<html>502</html>' 'vless://broken' 'trojan://test@0.0.0.0:1' 'vless://test@host:443 extra'; do
  echo "$record" > "$tmp/in"; check no
done
printf 'vless://test@proxy.invalid:443\n' > "$tmp/in"
echo "SUB_URL='http://example.invalid/s'" > "$tmp/conf"
check no
echo SUBSCRIPTION_CASES_OK
echo "SUB_URL='https://example.invalid/feed'" > "$tmp/conf"
awk 'BEGIN{for(i=1;i<=8;i++)printf "%s%s://test@host.invalid:%d",(i==1?"":"\n"),(i<=5?"vless":"hysteria2"),440+i}' > "$tmp/in"
check yes
[ "$(wc -l < "$tmp/out")" -eq 8 ]
[ "$(grep -c '^vless:' "$tmp/out")" -eq 5 ]
[ "$(grep -c '^hysteria2:' "$tmp/out")" -eq 3 ]
base64 "$tmp/in" > "$tmp/encoded"; mv "$tmp/encoded" "$tmp/in"
check yes
[ "$(wc -l < "$tmp/out")" -eq 8 ]
grep -q ':448$' "$tmp/out"
echo FINAL_RECORD_OK
# Exercise real transitions with mocked hardware. No host service is invoked.
sed '/^case .*1:-/,$d' scripts/adeptpro-watch.sh > "$tmp/functions"
. "$tmp/functions"
dir="$tmp"; app="$tmp"; svc=true
touch "$dir/checked"
clock(){ echo 900; }
clean(){ true; }
wan(){ [ "$online" = yes ]; }
dns(){ echo "$1" > "$dir/dns"; }
get(){ echo 127.0.0.42; }
engine(){ [ "$working" = yes ]; }
path_ok(){ engine; }
member_ok(){ false; }
nft(){ false; }
pidof(){ true; }
http(){ true; }
sleep(){ :; }
logger(){ :; }
online=no; working=no
tick
[ "$(cat "$dir/result")" = WAIT_WAN ]
online=yes
tick; tick
[ ! -f "$dir/dns" ]
tick
[ "$(cat "$dir/dns")" = wan ]
[ "$(cat "$dir/result")" = DEGRADED_DIRECT ]
tick; grep -q '^direct 0 1200 300$' "$dir/state"
save direct 0 899 300
# With set -e disabled as on router, failed trial must return to WAN.
(tick) || exit 1
grep -q '^direct 0 1500 600$' "$dir/state"
working=yes
save direct 0 899 600
tick
[ "$(cat "$dir/dns")" = proxy ]
grep -q '^proxy 0 0 300$' "$dir/state"
save trial 0 0 300
tick
[ "$(cat "$dir/dns")" = wan ]
echo TRANSITIONS_OK
# Test publication using a disposable mirror and offline package stand-in.
mkdir -p "$tmp/repo/scripts"
cp scripts/*.sh scripts/*.init "$tmp/repo/scripts/"
printf '%s\n' '#!/bin/sh' 'mkdir -p "$1"' > "$tmp/repo/scripts/sync-podkop-mirror.sh"
chmod +x "$tmp/repo/scripts/sync-podkop-mirror.sh"
SERVER_ROOT="$tmp/mirror" REPOSITORY_ROOT="$tmp/repo" bash deploy/bootstrap.adeptpro.online/scripts/publish-mirror.sh offline >/dev/null
entry=$tmp/mirror/current/openwrt/v1/bootstrap.sh
[ -s "$entry" ] && ! grep -q '@ROUTER_BUNDLE_SHA256@' "$entry" || exit 1
sed -n '/^stage_subscription() {/,/^}/p' "$entry" > "$tmp/stage"
. "$tmp/stage"
is_dry_run(){ return 1; }
fetch(){ cp "$1" "$2"; }
err(){ echo "$*" >&2; }
BASE_URL=$tmp/mirror/current/openwrt/v1
SUB_URL='https://example.invalid/s?x=1&y=2'
stage_subscription
[ -s "$STAGE/validated" ]
rm -rf "$STAGE"
echo '# different release' >> "$BASE_URL/scripts/adeptpro-watch.sh"
if (trap 'rm -rf "$STAGE"' EXIT; stage_subscription) 2>/dev/null; then exit 1; fi
echo MIRROR_OK
# A zero status with a failed diagnostic must not pass the boot gate.
sed -e 's|/etc/shadow|'"$tmp"'/shadow|' -e 's|/etc/podkop-remnawave/|'"$tmp"'/|g' -e 's|/tmp/adeptpro-watch/|'"$tmp"'/|g' scripts/adeptpro-runtime-state.sh > "$tmp/runtime"
echo 'root:locked:0' > "$tmp/shadow"
mock(){
  printf '#!/bin/sh\n%s\n' "$2" > "$tmp/$1"; chmod +x "$tmp/$1"
}
mock pidof 'echo 101'
mock sing-box 'exit 0'
mock tailscale 'if [ "$1" = status ]; then echo "{}"; else echo 100.64.0.1; fi'
mock jsonfilter 'if [ "$4" = "@.BackendState" ]; then echo Running; else echo true; fi'
mock logger 'exit 0'
mock uci '[ "$1" = changes ] || echo config'
mock podkop 'echo "❌ test failed"'
export PATH="$tmp:$PATH"
echo "CONFIG_HASH=$(echo config | sha256sum | cut -d' ' -f1)" > "$tmp/pending-runtime-reload"
cp "$tmp/pending-runtime-reload" "$tmp/boot-marker"
if sh "$tmp/runtime" check; then exit 1; fi
mock podkop 'echo "✅ OK"'
echo wrong > "$tmp/boot-marker"
if sh "$tmp/runtime" check; then exit 1; fi
cp "$tmp/pending-runtime-reload" "$tmp/boot-marker"
mock uci '[ "$1" = changes ] || echo changed'
rc=0
sh "$tmp/runtime" check || rc=$?
[ "$rc" = 3 ] && [ ! -e "$tmp/last-applied-runtime" ] || exit 1
cmp "$tmp/boot-marker" "$tmp/pending-runtime-reload"
mock uci '[ "$1" = changes ] || echo config'
echo MARKER_DRIFT_PRESERVED
sh "$tmp/runtime" check
[ -s "$tmp/last-applied-runtime" ]
echo BOOT_GATE_OK
# A change to LuCI lists alone can be accepted with a new marker.
echo "CONFIG_HASH=$(echo old | sha256sum | cut -d' ' -f1)" > "$tmp/pending-runtime-reload"
echo "NON_LIST_HASH=$(echo config | sha256sum | cut -d' ' -f1)" >> "$tmp/pending-runtime-reload"
cp "$tmp/pending-runtime-reload" "$tmp/boot-marker"
mock uci 'if [ "$1" != changes ]; then echo config; echo podkop.main.urltest_proxy_links=changed; fi'
rc=0
sh "$tmp/runtime" check || rc=$?
[ "$rc" = 3 ] || exit 1
mock uci 'if [ "$1" != changes ]; then echo config; echo podkop.main.community_lists=extra; fi'
sh "$tmp/runtime" check
[ ! -e "$tmp/pending-runtime-reload" ]
echo LIST_ONLY_CHANGE_OK
tags=$(awk 'BEGIN{for(i=1;i<=19;i++) print "main-" i "-out"}')
api(){ echo "$1"; }
jsonfilter(){ grep -q '^main-19-out/' && echo 200; }
probe_members
echo 19 > "$dir/member-next"
probe_members
tags=main-1-out
if probe_members; then exit 1; fi
echo DYNAMIC_GROUP_OK
# A preserved existing install must not cause set -e to abort the wizard.
sed -n '/^prepare_podkop_if_required() {/,/^}/p' scripts/bootstrap-openwrt-router.sh | sed "s|/etc/config/podkop|$tmp/existing|g" > "$tmp/prepare"
. "$tmp/prepare"
touch "$tmp/existing"
prepare_podkop_from_mirror(){ echo fetched > "$tmp/fetched"; }
UPDATE_PODKOP=0
prepare_podkop_if_required
[ ! -e "$tmp/fetched" ]
UPDATE_PODKOP=1
prepare_podkop_if_required
[ -s "$tmp/fetched" ]
echo REPEAT_INSTALL_OK
