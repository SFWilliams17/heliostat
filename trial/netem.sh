#!/bin/sh
# Make the container's network worse on purpose, to test Heliostat on unreliable connections.
#
# Run as root inside the container. Shapes traffic leaving eth0, which is the direction video travels to the viewer
# (and, through Tailscale, the encrypted tunnel that carries it). Needs the host's sch_netem kernel module loaded.
# With IN=1 the same profile also shapes traffic arriving on eth0 (input from the viewer), through an ifb device;
# that needs the host's ifb, act_mirred, cls_matchall and sch_ingress modules too. IN=only shapes incoming traffic
# alone, to test input with a clean video path.
#
#   netem.sh <profile>      apply a profile (IN=1 netem.sh <profile>: both directions)
#   netem.sh off            remove all shaping
#   netem.sh status         show what is applied
#
# Profiles (one-way, added to whatever the real network does):
#   lan       nothing; same as off
#   wifi      4 ms delay, 3 ms jitter, 0.2% loss
#   cable     15 ms delay, 3 ms jitter, 0.1% loss
#   mobile    35 ms delay, 12 ms jitter, 1% loss
#   bad       60 ms delay, 25 ms jitter, 3% loss
#   wifi-inorder, bad-inorder
#             the same, but packets stay in order. With jitter alone netem delays each packet on its own and
#             reorders them heavily, which real links rarely do, and Chrome then loses about a tenth of the
#             WebTransport datagrams before the page sees them (docs/baseline.md, flow control on a link that is too
#             small). A rate makes netem queue each packet behind the one before; the delay then sits near its top.
#   burst     15 ms delay, losses in short bursts (about 1% of packets, several in a row)
#   slow      15 ms delay, capped at 4 Mbit/s
#   tight     15 ms delay, capped at 1.5 Mbit/s
#   spike     5 ms delay normally; a 400 ms stall every 10 s (runs in the foreground; Ctrl+C ends it)
#   open      15 ms delay, no cap (slow and tight without their limit)
#   squeeze <rate> [before] [hold] [after]
#             15 ms delay throughout; no cap for <before> s (30), capped at <rate> (4mbit, 1500kbit) for <hold> s
#             (60), no cap again for <after> s (60), then off. The queue is kept across each change. Prints the time
#             of each change; runs in the foreground.
set -e
DEV=${DEV:-eth0}
IFB=${IFB:-ifb0}

clear() {
  tc qdisc del dev "$DEV" root 2>/dev/null || true
  tc qdisc del dev "$DEV" ingress 2>/dev/null || true
  ip link del "$IFB" 2>/dev/null || true
}
apply() {
  clear
  if [ "${IN:-0}" != only ]; then tc qdisc add dev "$DEV" root netem "$@"; fi
  if [ "${IN:-0}" != 0 ]; then
    # Incoming packets are redirected to the ifb device, whose outgoing queue applies the same netem settings.
    ip link add "$IFB" type ifb
    ip link set "$IFB" up
    tc qdisc add dev "$DEV" handle ffff: ingress
    tc filter add dev "$DEV" parent ffff: matchall action mirred egress redirect dev "$IFB"
    tc qdisc add dev "$IFB" root netem "$@"
  fi
}
change() {
  if [ "${IN:-0}" != only ]; then tc qdisc change dev "$DEV" root netem "$@"; fi
  if [ "${IN:-0}" != 0 ]; then tc qdisc change dev "$IFB" root netem "$@"; fi
}

case "${1:-status}" in
  off|lan) clear ;;
  wifi)    apply delay 4ms 3ms distribution normal loss 0.2% ;;
  cable)   apply delay 15ms 3ms distribution normal loss 0.1% ;;
  mobile)  apply delay 35ms 12ms distribution normal loss 1% ;;
  bad)     apply delay 60ms 25ms distribution normal loss 3% ;;
  wifi-inorder) apply delay 4ms 3ms distribution normal loss 0.2% rate 1gbit limit 10000 ;;
  bad-inorder)  apply delay 60ms 25ms distribution normal loss 3% rate 1gbit limit 10000 ;;
  burst)   apply delay 15ms loss gemodel 1% 30% 70% 0.1% ;;
  slow)    apply delay 15ms rate 4mbit limit 1000 ;;
  tight)   apply delay 15ms rate 1500kbit limit 1000 ;;
  spike)
    apply delay 5ms
    trap 'clear; exit 0' INT TERM
    while :; do
      sleep 10
      change delay 400ms
      sleep 0.4
      change delay 5ms
    done ;;
  open)    apply delay 15ms rate 1gbit limit 1000 ;;
  squeeze)
    # "rate 1gbit" stands for no cap: a netem change that names no rate keeps the old one.
    apply delay 15ms rate 1gbit limit 1000 >/dev/null
    trap 'clear; exit 0' INT TERM
    echo "$(date +%s.%N) open"
    sleep "${3:-30}"
    change delay 15ms rate "${2:?squeeze needs a rate, for example 4mbit}" limit 1000
    echo "$(date +%s.%N) limit $2"
    sleep "${4:-60}"
    change delay 15ms rate 1gbit limit 1000
    echo "$(date +%s.%N) open"
    sleep "${5:-60}"
    clear
    echo "$(date +%s.%N) off" ;;
  status) ;;
  *) echo "unknown profile: $1" >&2; exit 2 ;;
esac
tc qdisc show dev "$DEV"
if ip link show "$IFB" >/dev/null 2>&1; then tc qdisc show dev "$IFB"; fi
