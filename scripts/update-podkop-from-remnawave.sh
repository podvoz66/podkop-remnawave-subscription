#!/bin/sh
set -eu
# ADEPT_VALIDATOR_V1
umask 077

CONF="${ADEPT_CANDIDATE:-/etc/podkop-remnawave/subscription.conf}"
PENDING_RUNTIME_RELOAD='/etc/podkop-remnawave/pending-runtime-reload'

if [ ! -f "$CONF" ]; then
  echo "[ERROR] Missing config: $CONF"
  echo "[ERROR] Expected it to contain: SUB_URL='https://...'"
  exit 1
fi

SUB_URL=$(sed -n "s/^SUB_URL='\\([^']*\\)'$/\\1/p" "$CONF")
case "$SUB_URL" in https://?*) ;; *) echo "Invalid HTTPS subscription"; exit 1;; esac
case "$SUB_URL" in *[[:space:]]*|*'"'*|*'\'*) exit 1;; esac

if [ -z "${SUB_URL:-}" ]; then
  echo "[ERROR] SUB_URL is empty in $CONF"
  exit 1
fi

UCI_CFG='podkop'
MAIN_SEC='main'
USA_SEC='USA'
MANAGED_SUFFIX='-rwsub'
LINK_SCHEMES='(vless|ss|trojan|hysteria2|hy2)'

UA='Podkop-OpenWrt/1.0'
TIMEOUT='25'

TMP_SUB="/tmp/remnawave-sub.$$"
TMP_TXT="/tmp/remnawave-sub.$$.txt"
TMP_ALL="/tmp/remnawave-links-all.$$.list"
TMP_MAIN_SRC="/tmp/remnawave-links-main-src.$$.list"
TMP_USA_SRC="/tmp/remnawave-links-usa-src.$$.list"
TMP_MAIN_KEEP="/tmp/podkop-main-keep.$$.list"
TMP_USA_KEEP="/tmp/podkop-usa-keep.$$.list"
TMP_UCI="/tmp/podkop-uci.$$.batch"
TMP_CANDIDATE_DIR=''

cleanup() {
  rm -f "$TMP_SUB" "$TMP_TXT" "$TMP_ALL" "$TMP_MAIN_SRC" "$TMP_USA_SRC" "$TMP_MAIN_KEEP" "$TMP_USA_KEEP" "$TMP_UCI"
  [ -z "$TMP_CANDIDATE_DIR" ] || rm -rf "$TMP_CANDIDATE_DIR"
}
trap cleanup EXIT

section_exists() {
  sec="$1"
  uci -q show "${UCI_CFG}.${sec}" >/dev/null 2>&1
}

ensure_section() {
  sec="$1"

  if ! section_exists "$sec"; then
    echo "[INFO] Creating podkop.${sec} section"
    anon="$(uci add "$UCI_CFG" section)"
    uci rename "${UCI_CFG}.${anon}=${sec}"
  fi
}

normalize_links() {
  # Add Reality spiderX parameter only to VLESS Reality links.
  # Non-VLESS links must remain unchanged.
  sed '/^vless:\/\// { /security=reality/ { /[?&]spx=/! s/#/\&spx=%2F#/; } }'
}

mark_managed_link() {
  link="$1"

  case "$link" in
    *"${MANAGED_SUFFIX}") printf '%s\n' "$link" ;;
    *\#*) printf '%s\n' "$(printf '%s' "$link" | sed "s/#\([^#[:space:]]*\)$/#\1${MANAGED_SUFFIX}/")" ;;
    *) printf '%s\n' "${link}#rwsub" ;;
  esac
}

is_managed_link() {
  link="$1"

  case "$link" in
    *"${MANAGED_SUFFIX}"|*"#rwsub") return 0 ;;
    *) return 1 ;;
  esac
}

strip_managed_marker() {
  sed "s/${MANAGED_SUFFIX}$//; s/#rwsub$//"
}

collect_manual_links() {
  sec="$1"
  current_src_file="$2"
  output_file="$3"

  : > "$output_file"

  if ! section_exists "$sec"; then
    return 0
  fi

  {
    uci -q get "${UCI_CFG}.${sec}.urltest_proxy_links" 2>/dev/null || :
    uci -q get "${UCI_CFG}.${sec}.proxy_string" 2>/dev/null || :
  } \
    | tr ' ' '\n' \
    | grep -E "^${LINK_SCHEMES}://" \
    | while IFS= read -r link || [ -n "$link" ]; do
        [ -n "$link" ] || continue

        if is_managed_link "$link"; then
          continue
        fi

        norm="$(printf '%s\n' "$link" | strip_managed_marker)"

        if grep -Fxq "$norm" "$current_src_file" 2>/dev/null; then
          continue
        fi

        printf '%s\n' "$link"
      done >> "$output_file" || true
}

write_urltest_section() {
  sec="$1"
  keep_file="$2"
  managed_src_file="$3"

  echo "set ${UCI_CFG}.${sec}.connection_type='proxy'"
  echo "set ${UCI_CFG}.${sec}.proxy_config_type='urltest'"
  uci -q get "${UCI_CFG}.${sec}.proxy_string" >/dev/null 2>&1 &&
    echo "del ${UCI_CFG}.${sec}.proxy_string"
  uci -q get "${UCI_CFG}.${sec}.urltest_proxy_links" >/dev/null 2>&1 &&
    echo "del ${UCI_CFG}.${sec}.urltest_proxy_links"

  if [ -s "$keep_file" ]; then
    while IFS= read -r link || [ -n "$link" ]; do
      [ -n "$link" ] || continue
      esc="$(printf "%s" "$link" | sed "s/'/'\\\\''/g")"
      echo "add_list ${UCI_CFG}.${sec}.urltest_proxy_links='${esc}'"
    done < "$keep_file"
  fi

  if [ -s "$managed_src_file" ]; then
    while IFS= read -r link || [ -n "$link" ]; do
      [ -n "$link" ] || continue
      marked="$(mark_managed_link "$link")"
      esc="$(printf "%s" "$marked" | sed "s/'/'\\\\''/g")"
      echo "add_list ${UCI_CFG}.${sec}.urltest_proxy_links='${esc}'"
    done < "$managed_src_file"
  fi

  echo "set ${UCI_CFG}.${sec}.urltest_check_interval='3m'"
  echo "set ${UCI_CFG}.${sec}.urltest_tolerance='50'"
  echo "set ${UCI_CFG}.${sec}.urltest_testing_url='https://www.gstatic.com/generate_204'"
}

echo "[INFO] Downloading Remnawave subscription..."

if [ -n "${ADEPT_INPUT:-}" ]; then
  cp "$ADEPT_INPUT" "$TMP_SUB"
else
printf 'url = "%s"\n' "$SUB_URL" | curl -K - --proto '=https' --proto-redir '=https' --max-filesize 2097152 -fsSL \
  --connect-timeout "$TIMEOUT" \
  --max-time "$TIMEOUT" \
  -H "User-Agent: $UA" \
  -H "Accept: */*" \
  -o "$TMP_SUB"
fi

if grep -Eq "${LINK_SCHEMES}://" "$TMP_SUB"; then
  cp "$TMP_SUB" "$TMP_TXT"
else
  if base64 -d "$TMP_SUB" > "$TMP_TXT" 2>/dev/null; then
    :
  else
    echo "[ERROR] Cannot decode subscription as base64 and no supported proxy links found."
    exit 1
  fi
fi

# A final record is valid even when the response has no trailing newline.
awk '{sub(/\r$/, "")} NF {print $0}' "$TMP_TXT" > "$TMP_ALL"
if grep -Ev "^${LINK_SCHEMES}://[^[:space:]'\"]+$" "$TMP_ALL" | grep -q .; then
  echo "[ERROR] Unsupported or malformed subscription record"
  exit 1
fi
if ! awk '
  /^ss:\/\// { if(length($0)<12) exit 1; next }
  { if ($0 !~ /:\/\/[^@]+@[^\/?#]+:[0-9]+([\/?#]|$)/) exit 1 }
' "$TMP_ALL"; then
  echo "[ERROR] Incomplete connection record"
  exit 1
fi
normalize_links < "$TMP_ALL" > "$TMP_TXT"
cp "$TMP_TXT" "$TMP_ALL"

if [ ! -s "$TMP_ALL" ]; then
  echo "[ERROR] No supported proxy links found in subscription."
  exit 1
fi

# Safety guard: never apply Remnawave placeholder links to Podkop.
# This must happen before backup and before any UCI changes.
if grep -Eq '@0\.0\.0\.0:1|00000000-0000-0000-0000-000000000000|App%20not%20supported|App not supported' "$TMP_ALL"; then
  echo "[ERROR] Subscription returned placeholder / App not supported link."
  echo "[ERROR] Refusing to apply invalid links to Podkop."
  echo "[ERROR] Fix Remnawave user/squad/hosts/HWID/subscription settings first, then rerun."
  exit 1
fi

if [ -n "${ADEPT_VALIDATE:-}" ]; then
  cp "$TMP_ALL" "$ADEPT_VALIDATE"
  exit 0
fi
exec 8>/var/lock/adeptpro-router.lock
flock -n 8 || { echo "Router update busy"; exit 1; }

USA_EXISTS=0
if section_exists "$USA_SEC"; then
  USA_EXISTS=1
fi

if [ "$USA_EXISTS" -eq 1 ]; then
  grep -E '@us\.adeptpro\.online:443|#.*us|#.*US|#.*usa|#.*USA' "$TMP_ALL" > "$TMP_USA_SRC" || true
  grep -Ev '@us\.adeptpro\.online:443|#.*us|#.*US|#.*usa|#.*USA' "$TMP_ALL" > "$TMP_MAIN_SRC" || true
else
  cp "$TMP_ALL" "$TMP_MAIN_SRC"
  : > "$TMP_USA_SRC"
fi

ALL_COUNT="$(wc -l < "$TMP_ALL" | tr -d ' ')"
VLESS_COUNT="$(grep -c '^vless://' "$TMP_ALL" 2>/dev/null || true)"
SS_COUNT="$(grep -c '^ss://' "$TMP_ALL" 2>/dev/null || true)"
TROJAN_COUNT="$(grep -c '^trojan://' "$TMP_ALL" 2>/dev/null || true)"
HY2_COUNT="$(grep -cE '^(hysteria2|hy2)://' "$TMP_ALL" 2>/dev/null || true)"
MAIN_RW_COUNT="$(wc -l < "$TMP_MAIN_SRC" | tr -d ' ')"
USA_RW_COUNT="$(wc -l < "$TMP_USA_SRC" | tr -d ' ')"

if [ "$ALL_COUNT" -ne "$((VLESS_COUNT + SS_COUNT + TROJAN_COUNT + HY2_COUNT))" ] ||
   [ "$ALL_COUNT" -ne "$((MAIN_RW_COUNT + USA_RW_COUNT))" ]; then
  echo "[ERROR] Subscription count mismatch; refusing to write UCI."
  exit 1
fi

echo "[INFO] Found subscription links total: $ALL_COUNT"
echo "[INFO] Found VLESS links: $VLESS_COUNT"
echo "[INFO] Found Shadowsocks links: $SS_COUNT"
echo "[INFO] Found Trojan links: $TROJAN_COUNT"
echo "[INFO] Found Hysteria2 links: $HY2_COUNT"
echo "[INFO] USA section exists: $USA_EXISTS"
echo "[INFO] Remnawave links for main: $MAIN_RW_COUNT"
echo "[INFO] Remnawave links for USA: $USA_RW_COUNT"

if [ "$ALL_COUNT" -lt 1 ]; then
  echo "[ERROR] Subscription contains no supported proxy links. Refusing to apply."
  exit 1
fi

MAIN_EXISTS=0
if section_exists "$MAIN_SEC"; then
  MAIN_EXISTS=1
fi

collect_manual_links "$MAIN_SEC" "$TMP_MAIN_SRC" "$TMP_MAIN_KEEP"

if [ "$USA_EXISTS" -eq 1 ]; then
  collect_manual_links "$USA_SEC" "$TMP_USA_SRC" "$TMP_USA_KEEP"
fi

MAIN_MANUAL_COUNT="$(wc -l < "$TMP_MAIN_KEEP" | tr -d ' ')"
USA_MANUAL_COUNT=0

if [ "$USA_EXISTS" -eq 1 ]; then
  USA_MANUAL_COUNT="$(wc -l < "$TMP_USA_KEEP" | tr -d ' ')"
fi

echo "[INFO] Preserved manual links in main: $MAIN_MANUAL_COUNT"

if [ "$USA_EXISTS" -eq 1 ]; then
  echo "[INFO] Preserved manual links in USA: $USA_MANUAL_COUNT"
fi

if [ "$MAIN_RW_COUNT" -eq 0 ] && [ "$MAIN_MANUAL_COUNT" -eq 0 ]; then
  echo "[ERROR] main section would become empty. Refusing to apply."
  echo "[ERROR] Add at least one non-USA link, remove USA-only split, or add manual main link."
  exit 1
fi

{
  if [ "$MAIN_EXISTS" -eq 0 ]; then
    echo "set ${UCI_CFG}.${MAIN_SEC}=section"
  fi

  write_urltest_section "$MAIN_SEC" "$TMP_MAIN_KEEP" "$TMP_MAIN_SRC"
  if [ "${ROUTER_PROFILE:-preserve}" = new ]; then
    current_lists="$(uci -q get podkop.main.community_lists || :)"
    for list in russia_inside discord meta twitter telegram google_ai roblox; do
      case " $current_lists " in
        *" $list "*) ;;
        *) echo "add_list podkop.main.community_lists='$list'";;
      esac
    done
  fi

  if [ "$USA_EXISTS" -eq 1 ]; then
    if [ "$USA_RW_COUNT" -gt 0 ] || [ "$USA_MANUAL_COUNT" -gt 0 ]; then
      write_urltest_section "$USA_SEC" "$TMP_USA_KEEP" "$TMP_USA_SRC"
    else
      echo "[INFO] USA section exists but has no links. Leaving it unchanged." >&2
    fi
  fi

  echo "commit ${UCI_CFG}"
} > "$TMP_UCI"

if uci -q changes "$UCI_CFG" | grep -q .; then
  echo "[ERROR] Pending Podkop UCI changes detected. Refusing semantic comparison."
  exit 1
fi

TMP_CANDIDATE_DIR="$(mktemp -d /tmp/podkop-remnawave-candidate.XXXXXX)"
chmod 700 "$TMP_CANDIDATE_DIR"
mkdir "$TMP_CANDIDATE_DIR/.uci"
cp /etc/config/podkop "$TMP_CANDIDATE_DIR/podkop"

if ! uci -c "$TMP_CANDIDATE_DIR" -t "$TMP_CANDIDATE_DIR/.uci" -q batch < "$TMP_UCI"; then
  echo "[ERROR] Cannot build isolated Podkop candidate state."
  exit 1
fi

uci -q show "$UCI_CFG" > "$TMP_CANDIDATE_DIR/current.state"
uci -c "$TMP_CANDIDATE_DIR" -t "$TMP_CANDIDATE_DIR/.uci" -q show "$UCI_CFG" > "$TMP_CANDIDATE_DIR/candidate.state"

# Confirm UCI retained all managed and manual entries before touching the live file.
verify_count() {
  count=$(uci -c "$TMP_CANDIDATE_DIR" -t "$TMP_CANDIDATE_DIR/.uci" -q get "podkop.$1.urltest_proxy_links" |
    tr ' ' '\n' | grep -Ec "^${LINK_SCHEMES}://" || :)
  [ "$count" = "$2" ] || { echo "[ERROR] Candidate count mismatch in $1"; exit 1; }
}
verify_count main "$((MAIN_RW_COUNT + MAIN_MANUAL_COUNT))"
if [ "$USA_EXISTS" -eq 1 ] && [ "$((USA_RW_COUNT + USA_MANUAL_COUNT))" -gt 0 ]; then
  verify_count USA "$((USA_RW_COUNT + USA_MANUAL_COUNT))"
fi

if cmp -s "$TMP_CANDIDATE_DIR/current.state" "$TMP_CANDIDATE_DIR/candidate.state"; then
  RESTART_REQUIRED=NO
  LOG_MSG="RemnaWave managed configuration unchanged; runtime remains untouched"
  echo "[INFO] $LOG_MSG"
  logger -t remnawave-update "$LOG_MSG" 2>/dev/null || true
  echo "CONFIG_CHANGED=NO"
  echo "UCI_COMMIT=NO"
  echo "PODKOP_RESTART=NO"
  echo "SINGBOX_RESTART=NO"
  echo "SINGBOX_KILL=NO"
else
  RESTART_REQUIRED=NO
  LOG_MSG="RemnaWave managed configuration changed; applying with deferred runtime reload"
  echo "[INFO] $LOG_MSG"
  logger -t remnawave-update "$LOG_MSG" 2>/dev/null || true

  BACKUP="/etc/config/podkop.backup.$(date +%Y%m%d-%H%M%S)"
  cp /etc/config/podkop "$BACKUP"
  echo "[INFO] Backup saved: $BACKUP"

  if ! uci -q show "$UCI_CFG" | cmp -s - "$TMP_CANDIDATE_DIR/current.state"; then
    echo "Concurrent change before commit"
    exit 1
  fi
  # Install the exact isolated candidate. Avoid partially applied live batch edits.
  staged="/etc/config/.adeptpro-podkop.$$"
  cp "$TMP_CANDIDATE_DIR/podkop" "$staged"
  chmod 600 "$staged"
  if ! cmp -s /etc/config/podkop "$BACKUP" || [ -n "$(uci changes podkop)" ]; then
    rm -f "$staged"
    echo "Concurrent change; aborting"
    exit 1
  fi
  mv -f "$staged" /etc/config/podkop
  mkdir -p "$(dirname "$PENDING_RUNTIME_RELOAD")"
  snapshot="$(uci -q show "$UCI_CFG")"
  [ -n "$snapshot" ] || exit 1
  policy_independent_hash="$(printf '%s\n' "$snapshot" | sed '/^podkop[.][^.]*[.]community_lists=/d' | sha256sum | awk '{print $1}')"
  config_hash="$(printf '%s\n' "$snapshot" | sha256sum | awk '{print $1}')"
  marker_tmp="${PENDING_RUNTIME_RELOAD}.tmp.$$"
  {
    printf 'UPDATED_AT=%s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')"
    printf 'NON_LIST_HASH=%s\n' "$policy_independent_hash"
    printf 'CONFIG_HASH=%s\n' "$config_hash"
    printf 'RUNTIME_RELOAD_REQUIRED=YES\n'
  } > "$marker_tmp"
  chmod 600 "$marker_tmp"
  mv "$marker_tmp" "$PENDING_RUNTIME_RELOAD"
  echo "CONFIG_CHANGED=YES"
  echo "CONFIG_COMMITTED=YES"
  echo "RUNTIME_RELOAD_DEFERRED=YES"
  echo "PODKOP_RESTART=NO"
  echo "SINGBOX_RESTART=NO"
  echo "SINGBOX_KILL=NO"
fi

echo "[OK] RemnaWave update cycle completed. RESTART_REQUIRED=$RESTART_REQUIRED"
