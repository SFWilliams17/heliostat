#!/bin/sh
# Make the container's network worse on purpose, to test Heliostat on unreliable connections.
#
# Run as root inside the container. Shapes traffic leaving eth0, which is the direction video travels to the viewer
# (and, through Tailscale, the encrypted tunnel that carries it). Needs the host's sch_netem kernel module loaded.
#
#   netem.sh <profile>      apply a profile
#   netem.sh off            remove all shaping
#   netem.sh status         show what is applied
#
# Profiles (one-way, added to whatever the real network does):
#   lan       nothing; same as off
#   wifi      4 ms delay, 3 ms jitter, 0.2% loss
#   cable     15 ms delay, 3 ms jitter, 0.1% loss
#   mobile    35 ms delay, 12 ms jitter, 1% loss
#   bad       60 ms delay, 25 ms jitter, 3% loss
#   burst     15 ms delay, losses in short bursts (about 1% of packets, several in a row)
#   slow      15 ms delay, capped at 4 Mbit/s
#   tight     15 ms delay, capped at 1.5 Mbit/s
#   spike     5 ms delay normally; a 400 ms stall every 10 s (runs in the foreground; Ctrl+C ends it)
set -e
DEV=${DEV:-eth0}

clear() { tc qdisc del dev "$DEV" root 2>/dev/null || true; }
apply() { clear; tc qdisc add dev "$DEV" root netem "$@"; }

case "${1:-status}" in
  off|lan) clear ;;
  wifi)    apply delay 4ms 3ms distribution normal loss 0.2% ;;
  cable)   apply delay 15ms 3ms distribution normal loss 0.1% ;;
  mobile)  apply delay 35ms 12ms distribution normal loss 1% ;;
  bad)     apply delay 60ms 25ms distribution normal loss 3% ;;
  burst)   apply delay 15ms loss gemodel 1% 30% 70% 0.1% ;;
  slow)    apply delay 15ms rate 4mbit limit 1000 ;;
  tight)   apply delay 15ms rate 1500kbit limit 1000 ;;
  spike)
    apply delay 5ms
    trap 'clear; exit 0' INT TERM
    while :; do
      sleep 10
      tc qdisc change dev "$DEV" root netem delay 400ms
      sleep 0.4
      tc qdisc change dev "$DEV" root netem delay 5ms
    done ;;
  status) ;;
  *) echo "unknown profile: $1" >&2; exit 2 ;;
esac
tc qdisc show dev "$DEV"
