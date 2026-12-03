#!/bin/bash
# Compare Heliostat hosts back to back with the same trial code: host_bench.py (still screen), motion_bench.py
# (pointer moving) and the input-to-display test in a test Chrome (tools/browser-check.mjs, through an SSH forward).
# Run from the repo's top folder in Git Bash on the Windows PC:
#   trial/deploy/arch/compare.sh                       # 480 (Debian) and 9806 (Arch), two rounds, alternating
#   HOSTS="heliostat-arch:/opt/heliostat/bin/python3" ROUNDS=1 trial/deploy/arch/compare.sh
# On each host it copies this checkout's trial/ to ~dev/trial-compare, stops the heliostat service, runs a test
# sender (transient unit bench-sender, plain HTTP on 127.0.0.1:8083, its own --config-dir with a generated test
# password), measures, stops it and starts the service again. SENDER_ARGS adds sender arguments.
set -euo pipefail

HOSTS=${HOSTS:-"heliostat-gpu:/usr/bin/python3 heliostat-arch:/opt/heliostat/bin/python3"}
ROUNDS=${ROUNDS:-2}
SSHCFG=${SSHCFG:-C:/Hyper-V/heliostat-dev/ssh_config}
SENDER_ARGS=${SENDER_ARGS:-}
OUT=${OUT:-$(mktemp -d)}
PORT=8083 LOCAL=8093
fwd=""
trap '[ -n "$fwd" ] && kill $fwd 2>/dev/null' EXIT
mkdir -p "$OUT"
echo "results in $OUT"

host_sh() { ssh -F "$SSHCFG" "$1" "su - dev -c 'export XDG_RUNTIME_DIR=/run/user/1000; $2'"; }

prepare() { # host python
    tar czf - --exclude=__pycache__ --exclude=wlproto trial | ssh -F "$SSHCFG" "$1" \
        'rm -rf ~dev/trial-compare.new && mkdir ~dev/trial-compare.new && tar xzf - --no-same-owner -C ~dev/trial-compare.new &&
         rm -rf ~dev/trial-compare && mv ~dev/trial-compare.new/trial ~dev/trial-compare && rmdir ~dev/trial-compare.new &&
         chown -R dev:dev ~dev/trial-compare'
    host_sh "$1" "C=\$HOME/.config/heliostat-compare; mkdir -p -m 700 \$C; [ -s \$C/test-password ] || { (umask 077; head -c 18 /dev/urandom | base64 > \$C/test-password); cd ~/trial-compare && $2 sender_ws.py --config-dir \$C --set-password < \$C/test-password >/dev/null; }"
    ssh -F "$SSHCFG" "$1" 'cat ~dev/.config/heliostat-compare/test-password' > "$OUT/$1.password"
}

start_sender() { # host python
    host_sh "$1" "systemctl --user stop heliostat; systemctl --user stop bench-sender 2>/dev/null; systemctl --user reset-failed bench-sender 2>/dev/null;
        systemd-run --user --unit=bench-sender --collect --working-directory=\$HOME/trial-compare $2 sender_ws.py --port $PORT --bind 127.0.0.1 --insecure-http --encoder va --codec hevc --bitrate 16000 --wayland-display wayland-1 --config-dir \$HOME/.config/heliostat-compare $SENDER_ARGS >/dev/null; sleep 5"
}

stop_sender() { host_sh "$1" "systemctl --user stop bench-sender; systemctl --user start heliostat"; }

context() { # what else loads the shared CPU and GPU right now
    ssh proxmini 'uptime; for c in $(pct list | awk "/running/{print \$1}"); do printf "%s %s: " $c "$(pct config $c | awk "/^hostname/{print \$2}")"; pct exec $c -- sh -c "top -bn1 -w 200 | sed -n 8,10p | awk '"'"'{printf \"%s%% %s  \", \$9, \$12}'"'"'"; echo; done' 2>/dev/null || true
}

for r in $(seq "$ROUNDS"); do
    for hp in $HOSTS; do
        h=${hp%%:*} py=${hp#*:}
        echo "=== round $r: $h"
        [ "$r" = 1 ] && prepare "$h" "$py"
        context > "$OUT/$h.r$r.context"
        start_sender "$h" "$py"
        host_sh "$h" "cd ~/trial-compare && $py host_bench.py --url ws://localhost:$PORT/ws --seconds 20 --label $h-r$r --password-file ~/.config/heliostat-compare/test-password 2>/dev/null | tail -1" | tee -a "$OUT/host_bench.jsonl"
        host_sh "$h" "cd ~/trial-compare && $py motion_bench.py --url ws://localhost:$PORT/ws --seconds 15 --label $h-r$r --password-file ~/.config/heliostat-compare/test-password 2>/dev/null | tail -1" | tee -a "$OUT/motion_bench.jsonl"
        ssh -F "$SSHCFG" -N -o ExitOnForwardFailure=yes -L "127.0.0.1:$LOCAL:127.0.0.1:$PORT" "$h" & fwd=$!
        sleep 2
        rm -rf "$OUT/chrome"
        node tools/browser-check.mjs "http://localhost:$LOCAL" "$OUT/$h.password" "$OUT/chrome" "" "$h-r$r" 2>&1 |
            grep -E '"frames 2"|"input delay"|"round trip"' | tee -a "$OUT/browser.jsonl" || true
        kill $fwd 2>/dev/null; wait $fwd 2>/dev/null || true
        stop_sender "$h"
    done
done
rm -f "$OUT"/*.password
echo "=== done: $OUT"
