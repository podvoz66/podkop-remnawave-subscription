#!/bin/sh
# Invoked only after a working transparent path; never mix evidence across attempts.
set -eu
[ "${1:-}" = check ] || exit 2
PENDING_MARKER=/etc/podkop-remnawave/pending-runtime-reload
LAST_APPLIED_MARKER=/etc/podkop-remnawave/last-applied-runtime
log() { logger -t adeptpro-runtime-state "$1"; }
pidof sing-box >/dev/null
sing-box check -c /etc/sing-box/config.json >/dev/null 2>&1 || exit 1
# podkop global_check can exit zero while reporting failures. Do not log its dump.
report=$(podkop global_check 2>&1) || exit 1
case "$report" in ''|*❌*) log DIAGNOSTIC_FAILED; exit 1;; esac
ts=$(tailscale status --json 2>/dev/null) || exit 1
[ "$(jsonfilter -s "$ts" -e '@.BackendState')" = Running ]
[ "$(jsonfilter -s "$ts" -e '@.Self.Online')" = true ]
tailscale ip -4 | grep -Eq '^[0-9]+\.'
awk -F: '$1=="root" && length($2)>0 {ok=1} END{exit !ok}' /etc/shadow
[ -f "$PENDING_MARKER" ] || exit 0
cmp -s "$PENDING_MARKER" /tmp/adeptpro-watch/boot-marker || exit 1
expected=$(sed -n 's/^CONFIG_HASH=//p' "$PENDING_MARKER")
echo "$expected" | grep -Eq '^[0-9a-f]{64}$' || { log MALFORMED_MARKER; exit 1; }
[ "${#expected}" -eq 64 ] || exit 1
[ -z "$(uci changes podkop)" ] || exit 1
state=$(uci -q show podkop) || exit 1
[ -n "$state" ]
actual=$(printf '%s\n' "$state" | sha256sum | awk '{print $1}')
if [ "$actual" = "$expected" ]; then
  log CONFIG_HASH_MATCH=YES
else
  log CONFIG_HASH_MATCH=NO
  # Legacy markers do not identify which field changed. Never rebaseline them blindly.
  other=$(sed -n 's/^NON_LIST_HASH=//p' "$PENDING_MARKER")
  [ "${#other}" -eq 64 ] || exit 3
  current=$(printf '%s\n' "$state" | sed '/^podkop[.][^.]*[.]community_lists=/d' | sha256sum | awk '{print $1}')
  [ "$current" = "$other" ] || exit 3
  log ONLY_COMMUNITY_LISTS_CHANGED
fi
mv -f "$PENDING_MARKER" "$LAST_APPLIED_MARKER"
log BOOT_CHECKS_PASSED
