# Autonomous Podkop Fail-Open V2 — pilot record

Date: 2026-12-09. Status: installed on one AX3000T; partial acceptance only. Not a general rollout authorization. Related bootstrap defect: #10 (separate task).

## Architecture
OpenWrt 24.10.2, Podkop 0.7.24, podkop-engine 1.14.7-r31. Native engine failsafe stays enabled. Additional local BusyBox shell worker `/usr/bin/podkop-failopen.sh` is supervised by `/etc/init.d/podkop-failopen` (procd, START=99, STOP=10, respawn 3600 5 5). No dependency on a home computer or server. Tailscale is administrative access only.

## Observed V2 algorithm
- Startup grace 60 seconds; sleep 15 seconds between rounds.
- If sing-box is absent or Clash API group metadata is unavailable, reset failure count and defer to native failsafe.
- Read `main-urltest-out` group membership and current selection from the local Clash API. Check current member first, then other members, deduplicating tags matching `main-[0-9]*-out`.
- Individually query each member's delay endpoint; positive numeric delay means healthy. Per-probe API timeout 5 seconds; curl bound 7 seconds.
- Any successful member resets consecutive failures. Three rounds with tested members but no successes invoke the native `/etc/init.d/podkop stop` operation. No automatic restart after emergency stop; manual start remains possible.
- V1 group-level delay probe was rejected: group probe timed out while individual member probe succeeded.

## Evidence
- Native STOP → direct provider internet → START manually verified on a LAN client.
- V2 syntax check, service running and autostart confirmed; native failsafe and sing-box running; URLTest successful delay 161 ms; Tailscale online; available RAM 37.6 MiB. No failure logs in observed interval.
- Full outage and reboot acceptance not performed. Direct internet after an automatic V2 stop has not yet been observed.

## Before fleet rollout
Validate using neutral independent test targets; distinguish probe/API failures from actual outage, handle incomplete membership and startup/list-update races, confirm direct WAN connectivity and DNS cleanup. Test deliberate manual stop, one failed connection, total outage, reboot, rollback, and independent administrative access. Avoid treating a single unavailable test resource as proof of total outage. Confirm memory/CPU overhead and timing with different membership counts. Keep deployment opt-in; do not integrate into bootstrap until separate acceptance. No automatic recovery currently implemented; require a distinct design that honors manual stop and avoids flapping.

## Operations and rollback
Check `/etc/init.d/podkop-failopen status`, `/etc/init.d/podkop-engine status`, `logread -e podkop-failopen`. To deactivate only the supplemental worker, stop and disable `podkop-failopen`; do not disable native engine failsafe. The pilot installer backed up the prior worker and service in a root-only timestamped directory. Restore only after reviewing the prior version (V1 was rejected). No credentials or infrastructure addresses are included.
