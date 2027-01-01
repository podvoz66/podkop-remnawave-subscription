#!/bin/sh
# One owner per router. Close the lock descriptor before spawning services.
set -u
umask 077
dir=/tmp/adeptpro-watch
app=/etc/podkop-remnawave
cfg=/etc/sing-box/config.json
dh='dhcp.@dnsmasq[0]'
svc=/etc/init.d/podkop
get() { uci -q get "$dh.$1"; }
clock() { cut -d. -f1 /proc/uptime; }
event() {
  [ "$(cat "$dir/result" 2>/dev/null)" != "$1" ] || return 0
  echo "$1" > "$dir/result"
  logger -t adeptpro-watch "$1"
}
save() {
  echo "$1 $2 $3 $4" > "$dir/new" && mv "$dir/new" "$dir/state"
}
http() { curl --noproxy '*' -4fsS --connect-timeout 4 --max-time 8 "$1" 2>/dev/null; }
address() { http "$1" | jsonfilter -e '@.IP' 2>/dev/null | grep -E '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$'; }
wan() {
  ip -4 route show default | grep -q 'dev wan' &&
  grep -q '^nameserver ' /tmp/resolv.conf.d/resolv.conf.auto
}
clean() {
  [ -z "$(uci changes dhcp)" ] && [ -z "$(uci changes podkop)" ] &&
  [ "$(uci -q get podkop.settings.dont_touch_dhcp)" = 1 ] &&
  [ "$(get resolvfile || echo /tmp/resolv.conf.d/resolv.conf.auto)" = /tmp/resolv.conf.d/resolv.conf.auto ] &&
  case "$(get server)" in ''|127.0.0.42) true;; *) false;; esac
}
dns() {
  clean || return 1
  if [ "$1" = wan ]; then
    [ -z "$(get server)" ] && [ "$(get noresolv)" = 0 ] && return 0
    [ -z "$(get server)" ] || uci delete "$dh.server" || return 1
    uci set "$dh.noresolv=0" || return 1
  else
    [ "$(get server)" = 127.0.0.42 ] && [ "$(get noresolv)" = 1 ] && return 0
    [ -n "$(get server)" ] || uci add_list "$dh.server=127.0.0.42" || return 1
    uci set "$dh.noresolv=1" || return 1
  fi
  uci commit dhcp && /etc/init.d/dnsmasq restart 9>&-
}
engine() {
  pidof sing-box >/dev/null &&
  nft list chain inet PodkopTable proxy 2>/dev/null | grep -q tproxy &&
  dig +time=2 +tries=1 +short @127.0.0.42 fakeip.podkop.fyi A | grep -Eq '^198\.(18|19)\.'
}
path_ok() {
  engine && [ "$(get server)" = 127.0.0.42 ] && [ "$(get noresolv)" = 1 ] &&
  dig +time=2 +tries=1 +short @127.0.0.1 ip.podkop.fyi A | grep -Eq '^198\.(18|19)\.' || return 1
  a=$(address https://fakeip.podkop.fyi/check) || return 1
  b=$(address https://ip.podkop.fyi/check) || return 1
  [ "$a" != "$b" ]
}
# Probe individual members, never classify an unavailable control API as a dead pool.
member_ok() {
  host=$(jsonfilter -i "$cfg" -e '@.experimental.clash_api.external_controller') || return 2
  lan=$(uci -q get network.lan.ipaddr) || return 2
  case "$host" in "127.0.0.1:9090"|"$lan:9090") ;; *) return 2;; esac
  key=$(jsonfilter -i "$cfg" -e '@.experimental.clash_api.secret' 2>/dev/null || :)
  api() {
    { [ -z "$key" ] || printf 'Authorization: Bearer %s\n' "$key"; } |
      curl --noproxy '*' -fsS --max-time 6 -H @- "http://$host/proxies/$1" 2>/dev/null
  }
  group=$(api main-urltest-out) || return 2
  tags=$(jsonfilter -s "$group" -e '@.all[*]') || return 2
  [ -n "$tags" ] || return 2
  probe_members
}
probe_members() {
  # Bound outage latency by elapsed time. Resume from the next member on another round.
  until_time=$(( $(clock) + 24 ))
  start=$(cat "$dir/member-next" 2>/dev/null || echo 1)
  case "$start" in ''|*[!0-9]*) start=1;; esac
  printf '%s\n' "$tags" | grep -Ev '^main-[0-9]+-out$' | grep -q . && return 2
  ordered=$(printf '%s\n' "$tags" | awk -v n="$start" 'NR<n {a[NR]=$0;next} {print} END{for(i=1;i<n && i<=NR;i++) print a[i]}')
  total=$(printf '%s\n' "$tags" | wc -l)
  [ "$start" -le "$total" ] || start=1
  for tag in $ordered; do
    echo "$tag" | grep -Eq '^main-[0-9]+-out$' || return 2
    if [ "$(clock)" -ge "$until_time" ]; then
      echo "$start" > "$dir/member-next"
      event MEMBER_CHECK_INCOMPLETE
      return 2
    fi
    start=$((start % total + 1))
    api "$tag/delay?timeout=4000&url=https%3A%2F%2Fwww.gstatic.com%2Fgenerate_204" |
      jsonfilter -e '@.delay' 2>/dev/null | grep -Eq '^[1-9][0-9]*$' && { rm -f "$dir/member-next"; return 0; }
  done
  return 1
}
direct() {
  save direct 0 "$(( $(clock) + $1 ))" "$1" || return 1
  dns wan || { event DNS_SWITCH_FAILED; return 1; }
  "$svc" stop 9>&- >/dev/null 2>&1
  if nft list table inet PodkopTable >/dev/null 2>&1; then event RESIDUAL_RULES
  elif http https://example.org/ >/dev/null || http https://www.apple.com/library/test/success.html >/dev/null; then event DEGRADED_DIRECT
  else event DIRECT_UNCONFIRMED; fi
}
recover() {
  save trial 0 0 "$1" || return 1
  rm -f "$dir/checked"
  event RECOVERING
  "$svc" restart 9>&- >/dev/null 2>&1
  for i in 1 2 3 4 5 6; do
    sleep 5
    engine || continue
    # Do not keep clients on the proxy resolver during a failed recovery.
    dns proxy || break
    if path_ok; then save proxy 0 0 300; event PROXY_OK; return 0; fi
    break
  done
  direct "$1"
}
tick() {
  mode=proxy; errors=0; due=0; delay=300
  if [ -s "$dir/state" ]; then read -r mode errors due delay < "$dir/state" || return 1; fi
  clean || { event CONFIG_CONFLICT; return; }
  wan || { event WAIT_WAN; return; }
  case "$mode" in
    trial) direct 300; return;;
    direct)
      dns wan || { event DNS_SWITCH_FAILED; return; }
      if nft list table inet PodkopTable >/dev/null 2>&1; then
        "$svc" stop 9>&- >/dev/null 2>&1
      fi
      [ "$(clock)" -ge "$due" ] || return 0
      delay=$((delay*2)); [ "$delay" -le 3600 ] || delay=3600
      recover "$delay"; return;;
  esac
  if ! engine && [ "$(get server)" = 127.0.0.42 ]; then
    # WAN resolver can be restored immediately if the local DNS process has exited.
    if ! pidof sing-box >/dev/null; then direct 300; return; fi
  fi
  if engine && [ -z "$(get server)" ]; then dns proxy || { event DNS_SWITCH_FAILED; return; }; fi
  if path_ok; then
    save proxy 0 0 300
    if [ ! -f "$dir/checked" ]; then
      if /usr/libexec/adeptpro-runtime-state.sh check; then
        touch "$dir/checked"
      else
        case "$?" in
          3) event PROXY_OK_CONFIG_DRIFT;;
          *) event VALIDATION_PENDING;;
        esac
        return
      fi
    fi
    if [ -f "$app/pending-runtime-reload" ]; then event UPDATE_PENDING; else event ROUTER_CHECKS_OK; fi
    return
  fi
  errors=$((errors+1))
  save proxy "$errors" 0 300
  event "FAILED_PROBE_$errors"
  [ "$errors" -ge 3 ] || return 0
  if engine; then
    # One failed reference website is insufficient evidence of outage.
    if http https://www.youtube.com/generate_204 >/dev/null &&
       dig +time=2 +tries=1 +short @127.0.0.1 www.youtube.com A | grep -Eq '^198\.(18|19)\.'; then
      save proxy 0 0 300; event PARTIAL_CHECK; return
    fi
  fi
  # Distinguish broken transparent routing from a dead pool without leaking API output.
  if engine && member_ok; then
    event MEMBER_OK_PATH_FAILED
    recover 300
    return
  fi
  direct 300
}
case "${1:-}" in
  status) cat "$dir/result" "$dir/state"; exit;;
  daemon)
    mkdir -p "$dir" || exit 1
    if [ ! -e "$dir/boot-marker" ]; then
      if [ -f "$app/pending-runtime-reload" ]; then
        cp "$app/pending-runtime-reload" "$dir/boot-marker" || exit 1
      else
        : > "$dir/boot-marker"
      fi
    fi
    sleep 60
    while :; do
      (flock -n 9 && tick) 9>/var/lock/adeptpro-router.lock
      sleep 60
    done;;
  *) exit 2;;
esac
