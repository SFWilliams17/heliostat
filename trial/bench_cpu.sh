#!/bin/bash
# Like run_variants.sh, and also samples CPU use of the sender and GNOME Shell during each run.
# Usage: bench_cpu.sh SECONDS < variants   (each line: label|sender arguments)
seconds=$1
export XDG_RUNTIME_DIR=/run/user/$(id -u)
cd ~/trial
pgrep -f '[f]oot --font' >/dev/null || (WAYLAND_DISPLAY=heliostat-0 nohup foot --font=monospace:size=28 sh -c 'while :; do printf "\r%s  " "$(date +%H:%M:%S.%N | cut -c1-12)"; sleep 0.016; done' >/dev/null 2>&1 &)
gdbus call --session --dest org.gnome.Shell --object-path /org/gnome/Shell --method org.freedesktop.DBus.Properties.Set org.gnome.Shell OverviewActive "<false>" >/dev/null 2>&1
while IFS='|' read -r label sargs; do
  [ -z "$label" ] && continue
  pkill -f 'sender_ws[.]py'; sleep 1
  eval "python3 sender_ws.py --port 8082 $sargs" > sender_ws.log 2>&1 &
  sender=$!
  sleep 3
  python3 host_bench.py --seconds "$seconds" --label "$label" > /tmp/bench.json &
  bench=$!
  sleep $(( seconds / 2 ))
  # Percent of one core, summed per process name, over a 5 second window.
  cpu=$(top -bn2 -d 5 -w 200 | awk '/^top -/{n++} n==2 && /python3|gnome-shell/{s[$NF]+=$9} END{for(k in s) printf "%s=%.0f%% ", k, s[k]}')
  wait "$bench"
  python3 - "$label" "$cpu" <<'PY'
import json, sys
d = json.load(open("/tmp/bench.json"))
print(f"{sys.argv[1]:<12} sent {d['sent_avg']} ms p95 {d['sent_p95']} max {d['sent_max']} | "
      f"convert {round(d['converted_avg'] - d['to_convert_avg'], 2)} encode {round(d['encoded_avg'] - d['converted_avg'], 2)} | "
      f"fps {d['fps_sent']} | {d['kbps']} kbit/s | cpu {sys.argv[2]}")
PY
  grep -iE 'warning|error' sender_ws.log | cut -c1-150 | head -2
  kill "$sender" 2>/dev/null; wait "$sender" 2>/dev/null
done
