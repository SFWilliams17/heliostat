#!/bin/bash
# One congestion run: the link to the viewer is capped in the middle of a stream, and everything is logged.
#
#   S=<scratch dir> LABEL=slow RATE=4mbit [BEFORE=30 HOLD=60 AFTER=60] [ARGS="extra sender arguments"] \
#     [QUERY="page query"] [START=0] tools/congestion-run.sh
#
# Another container: SSH_HOST=heliostat-test-1 URL=https://192.0.2.39:8085 TLS="" (a self-signed certificate made in
# the config dir) and CHROME_ARGS="--ignore-certificate-errors-spki-list=<its key's hash> --webtransport-developer-mode"
# (WebTransport ignores the SPKI list and needs the second flag; TRIAL, CONFIG, PORT too).
#
# S holds creds/session (a session cookie value for the test sender's own --config-dir). On container 480 it runs,
# from $TRIAL (default /home/dev/trial-congestion): a test sender on port 8085 as the transient user unit
# heliostat-congestion (kept between runs; START=1 or new ARGS restart it), link_watch.py, and netem.sh squeeze,
# which caps the link after BEFORE seconds for HOLD seconds. tools/congestion-test.mjs watches in a test Chrome.
# Nothing is typed over SSH while the link is capped. Writes $S/runs/$LABEL.{page,host,link,shape,log}.jsonl and
# .meta; tools/congestion-report.mjs reads them.
# RATE=none: no cap at all, for a clear run of the same length. RATE=profile:<name> (wifi, bad, ...): that netem.sh
# profile for the whole run.
set -u
S=${S:?set S to a scratch folder with creds/session}
LABEL=${LABEL:?set LABEL}
RATE=${RATE:?set RATE, for example 4mbit, or none}
BEFORE=${BEFORE:-30}; HOLD=${HOLD:-60}; AFTER=${AFTER:-60}
TRIAL=${TRIAL:-/home/dev/trial-congestion}
CONFIG=${CONFIG:-/home/dev/.config/heliostat-congestion}
PORT=${PORT:-8085}
ARGS=${ARGS:-}; QUERY=${QUERY:-}
SSH_HOST=${SSH_HOST:-heliostat-gpu}
BIND=${BIND:-127.0.0.1}
TLS=${TLS---cert /home/dev/.config/heliostat/tls/tailnet.crt --key /home/dev/.config/heliostat/tls/tailnet.key}
G=/c/Hyper-V/heliostat-dev/ssh_config
U=${URL:-https://heliostat-gpu.example.ts.net:$PORT}
export CHROME_ARGS=${CHROME_ARGS:-}
N="node"
LOGS=/home/dev/congestion-logs
cd "$(dirname "$0")/.."
mkdir -p "$S/runs"
out="$S/runs/$LABEL"
dev() { ssh -F $G $SSH_HOST "sudo -u dev bash -c 'export XDG_RUNTIME_DIR=/run/user/1000 WAYLAND_DISPLAY=wayland-1; $1'"; }
root() { ssh -F $G $SSH_HOST "$1"; }

# The film must be playing: two screenshots a second apart differ, and Firefox is there.
playing=$(dev "pgrep -c firefox-esr >/dev/null && grim -t ppm /tmp/cg1.ppm && sleep 1 && grim -t ppm /tmp/cg2.ppm && ! cmp -s /tmp/cg1.ppm /tmp/cg2.ppm && echo yes; rm -f /tmp/cg1.ppm /tmp/cg2.ppm")
[ "$playing" = yes ] || { echo "the film is not playing on the desktop" >&2; exit 1; }

command="/usr/bin/python3 $TRIAL/sender_ws.py --port $PORT --bind $BIND --encoder va --codec hevc --bitrate 16000 --config-dir $CONFIG --wayland-display wayland-1 $TLS --log-bitrate --stats-log $LOGS/host.jsonl $ARGS"
running=$(dev "systemctl --user show heliostat-congestion -p ActiveState --value; cat $LOGS/command 2>/dev/null")
if [ "${START:-0}" = 1 ] || [ "$running" != "active
$command" ]; then
  dev "mkdir -p $LOGS; systemctl --user stop heliostat-congestion 2>/dev/null; systemctl --user reset-failed heliostat-congestion 2>/dev/null; echo \"$command\" > $LOGS/command; systemd-run --user --quiet --unit heliostat-congestion --working-directory=$TRIAL $command; sleep 3"
fi

# This PC's clock against the container's, on the clear link.
before=$(date +%s.%N); host=$(root "date +%s.%N"); after=$(date +%s.%N)
total=$((BEFORE + HOLD + AFTER))
{ echo "label=$LABEL rate=$RATE before=$BEFORE hold=$HOLD after=$AFTER args=\"$ARGS\" query=\"$QUERY\""
  echo "clock pc_before=$before host=$host pc_after=$after"; } > "$out.meta"

rm -rf "$S/chrome-cg"; mkdir -p "$S/chrome-cg"
# Input tests: one before the cap, two under it (after it has had time to settle), two after it lifts.
inputs=${INPUTS:-$((BEFORE - 14)),$((BEFORE + 20)),$((BEFORE + HOLD - 14)),$((BEFORE + HOLD + 12)),$((total - 14))}
"$N" tools/congestion-test.mjs $U "cookie:$(cygpath -w "$S/creds/session")" "$(cygpath -w "$S/chrome-cg")" $((total + 12)) "$inputs" "$QUERY" > "$out.page.jsonl" 2> "$out.page.err" &
page=$!
sleep 10   # Chrome starts, signs in and streams
shape="/bin/sh $TRIAL/netem.sh squeeze $RATE $BEFORE $HOLD $AFTER"
[ "$RATE" = none ] && shape="/bin/sh -c 'echo \$(date +%s.%N) open; sleep $total; echo \$(date +%s.%N) off'"
case "$RATE" in profile:*) shape="/bin/sh -c '$TRIAL/netem.sh ${RATE#profile:} >/dev/null; echo \$(date +%s.%N) open; sleep $total; $TRIAL/netem.sh off >/dev/null; echo \$(date +%s.%N) off'" ;; esac
root "systemctl reset-failed heliostat-cg-link heliostat-cg-shape 2>/dev/null; mkdir -p /run/heliostat-cg; rm -f /run/heliostat-cg/*; systemd-run --quiet --unit heliostat-cg-link -p StandardOutput=file:/run/heliostat-cg/link.jsonl /usr/bin/python3 $TRIAL/link_watch.py --seconds $((total + 4)); systemd-run --quiet --unit heliostat-cg-shape -p StandardOutput=file:/run/heliostat-cg/shape.log $shape"
wait $page
sleep 3
root "$TRIAL/netem.sh off >/dev/null; systemctl stop heliostat-cg-shape heliostat-cg-link 2>/dev/null; cat /run/heliostat-cg/link.jsonl" > "$out.link.jsonl"
root "cat /run/heliostat-cg/shape.log" > "$out.shape.log"
from=$(head -1 "$out.shape.log" | cut -d' ' -f1 | cut -d. -f1)
dev "awk -F\"[:,]\" -v from=$((from - 12)) \"\\\$2 + 0 >= from\" $LOGS/host.jsonl" > "$out.host.jsonl"
dev "journalctl --user -u heliostat-congestion --no-pager -o short-unix --since @$((from - 12)) | grep -E \"bitrate:|error|datagrams:|capture\"" > "$out.log" 2>/dev/null
rm -rf "$S/chrome-cg"
wc -l "$out".* | head -6
