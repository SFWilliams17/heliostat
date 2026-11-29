#!/bin/bash
# Runs sender_ws.py with each set of arguments read from stdin and measures it with host_bench.py.
# Usage: run_variants.sh RUNS SECONDS < variants   (each line: label|sender arguments)
runs=$1; seconds=$2
export XDG_RUNTIME_DIR=/run/user/$(id -u)
cd ~/trial
pgrep -f '[f]oot --font' >/dev/null || (WAYLAND_DISPLAY=heliostat-0 nohup foot --font=monospace:size=28 sh -c 'while :; do printf "\r%s  " "$(date +%H:%M:%S.%N | cut -c1-12)"; sleep 0.016; done' >/dev/null 2>&1 &)
gdbus call --session --dest org.gnome.Shell --object-path /org/gnome/Shell --method org.freedesktop.DBus.Properties.Set org.gnome.Shell OverviewActive "<false>" >/dev/null 2>&1
while IFS='|' read -r label sargs; do
  [ -z "$label" ] && continue
  pkill -f 'sender_ws[.]py'; sleep 1
  eval "python3 sender_ws.py --port 8082 $sargs" > sender_ws.log 2>&1 &
  sleep 3
  for r in $(seq 1 "$runs"); do python3 host_bench.py --seconds "$seconds" --label "$label #$r" || tail -3 sender_ws.log; done
done
pkill -f 'sender_ws[.]py'
