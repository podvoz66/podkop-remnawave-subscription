#!/bin/sh
set -eu
ROOT="$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)"
for script in bootstrap-openwrt-router.sh install-remote-access-tailscale.sh; do
  (
    file="$ROOT/scripts/$script"
    sh -n "$file"
    eval "$(sed -n '/^tailscale_existing_identity() {$/,/^}$/p' "$file")"
    eval "$(sed -n '/^wait_tailscale_online() {$/,/^}$/p' "$file")"
    step() { :; }
    err() { :; }
    tailscale_diagnostics() { :; }
    sleep() { :; }
    logread() { :; }
    pgrep() { :; }
    tailscale() {
      case "$*" in
        'status --json') [ "$CASE" != command_error ] || return 1; printf '%s\n' fixture ;;
        'ip -4') [ "$CASE" != no_ip ] || return 1; printf '%s\n' 100.64.0.10 ;;
        'status') printf '%s\n' 'old-router offline' 'old-router-1 active' ;;
        *) : ;;
      esac
    }
    jsonfilter() {
      input="$(cat)"
      [ "$input" = fixture ] || return 1
      [ "$CASE" != invalid_json ] || return 1
      case "$2" in
        '@.BackendState') case "$CASE" in needs_login) echo NeedsLogin ;; starting) echo Starting ;; *) echo Running ;; esac ;;
        '@.Self.Online') case "$CASE" in offline) echo false ;; *) echo true ;; esac ;;
        *) return 1 ;;
      esac
    }
    for CASE in duplicate_hostname offline no_ip invalid_json command_error needs_login starting; do
      if (wait_tailscale_online) >/dev/null 2>&1; then actual=pass; else actual=fail; fi
      expected=fail
      [ "$CASE" != duplicate_hostname ] || expected=pass
      [ "$actual" = "$expected" ] || { echo "$script $CASE FAIL"; exit 1; }
      echo "$script readiness $CASE PASS"
      rc=0
      tailscale_existing_identity || rc=$?
      case "$CASE" in
        duplicate_hostname|offline|no_ip) expected_rc=0 ;;
        needs_login) expected_rc=1 ;;
        *) expected_rc=2 ;;
      esac
      [ "$rc" = "$expected_rc" ] || { echo "$script identity $CASE FAIL"; exit 1; }
      echo "$script identity $CASE PASS"
    done
  )
done
