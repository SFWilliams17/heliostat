#!/bin/bash
# Usage: S=<scratch dir> PROFILES="lan wifi mobile" [MODES="--no-adapt|--adapt"] [OUT=file] tools/net-profiles.sh
# IN=1 shapes incoming traffic too (input). A mode is sender arguments, optionally followed by @ and a page query: "--datagrams@input=websocket".
# For each profile, and for flow control off then on: shape 480's network, (re)start a test sender on 8084, run one
# browser test. Writes one JSON line per run to $OUT.
# Set S to a private scratch folder holding creds/session (a session cookie value).
S=${S:?set S to a scratch folder with creds/session}
G=/c/Hyper-V/heliostat-dev/ssh_config
U=https://heliostat-gpu.example.ts.net:8084
N="node"
OUT=${OUT:-$S/net-results.jsonl}
cd $HOME/code/heliostat
sender() { # extra args. Runs the test sender as a transient user unit, so SSH returns at once.
  ssh -F $G heliostat-gpu "sudo -u dev bash -c 'export XDG_RUNTIME_DIR=/run/user/1000; systemctl --user stop heliostat-test 2>/dev/null; systemctl --user reset-failed heliostat-test 2>/dev/null; systemd-run --user --quiet --unit heliostat-test --working-directory=/home/dev/trial /usr/bin/python3 /home/dev/trial/sender_ws.py --port 8084 --bind 127.0.0.1 --encoder va --wayland-display wayland-1 --cert /home/dev/.config/heliostat/tls/tailnet.crt --key /home/dev/.config/heliostat/tls/tailnet.key $1; sleep 3'" >/dev/null 2>&1
}
for profile in $PROFILES; do
  IFS="|" read -ra modes <<< "${MODES:---no-adapt|--adapt}"
  for mode in "${modes[@]}"; do
    ssh -F $G heliostat-gpu "/home/dev/trial/netem.sh off >/dev/null"
    args=${mode%%@*}; query=""; [[ $mode == *@* ]] && query=${mode#*@}
    sender "$args"
    ssh -F $G heliostat-gpu "IN=${IN:-0} /home/dev/trial/netem.sh $profile >/dev/null"
    rm -rf "$S/chrome-net"; mkdir -p "$S/chrome-net"
    timeout 120 "$N" tools/net-test.mjs $U "cookie:$(cygpath -w "$S/creds/session")" "$(cygpath -w "$S/chrome-net")" "$profile ${mode//--/}" 20 "$query" 2>&1 | grep '^{' >> "$OUT" || echo "{\"label\":\"$profile ${mode//--/}\",\"error\":true}" >> "$OUT"
    tail -1 "$OUT" | cut -c1-200
  done
done
ssh -F $G heliostat-gpu "/home/dev/trial/netem.sh off >/dev/null; sudo -u dev bash -c 'XDG_RUNTIME_DIR=/run/user/1000 systemctl --user stop heliostat-test'"
rm -rf "$S/chrome-net"
echo done
