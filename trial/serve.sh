#!/bin/bash
# Restart the WebCodecs sender in the background with the given arguments, e.g. `serve.sh --encoder va`.
export XDG_RUNTIME_DIR=/run/user/$(id -u)
cd ~/trial
pkill -u "$(id -u)" -f 'python3 sender_ws[.]py'
sleep 1
nohup python3 sender_ws.py --port 8082 "$@" > sender_ws.log 2>&1 &
sleep 2
tail -1 sender_ws.log
