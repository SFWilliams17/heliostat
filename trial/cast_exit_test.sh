#!/bin/bash
# Does ending the sender (and with it the screen cast) crash the desktop?
#
#   cast_exit_test.sh <count> <TERM|KILL> [watching]
#
# Run on the host as the desktop's user, from the trial directory. Each round starts a test sender on port 8085, lets
# one viewer watch for a few seconds so the cast is open, then ends the sender: TERM is a normal stop (service
# restart, certificate renewal), KILL is the sender dying. With "watching" the sender ends while a viewer is still
# connected; a round in which the sender opened no screen cast counts as one with no video. Prints how many rounds changed the desktop's main process (a crash; the unit restarts it).
# CONFIG (default ~/.config/heliostat-crash) holds the test sender's password hash and its test-password file.
# For a desktop other than the live one: DESKTOP_UNIT (default hyprland-headless), WAYLAND (default wayland-1), PORT
# (default 8085) and ENVFILE, a file of VAR=value lines (DBUS_SESSION_BUS_ADDRESS, HYPRLAND_INSTANCE_SIGNATURE) the
# test sender gets, such as the one trial/deploy/hypr-057/private-start.sh writes.
count=${1:?count} signal=${2:?TERM or KILL} watching=${3:-}
export XDG_RUNTIME_DIR=/run/user/$(id -u)
CONFIG=${CONFIG:-$HOME/.config/heliostat-crash}
UNIT=heliostat-exit-test
DESKTOP_UNIT=${DESKTOP_UNIT:-hyprland-headless}
WAYLAND=${WAYLAND:-wayland-1}
PORT=${PORT:-8085}
SENDER_ENV=()
if [ -n "${ENVFILE:-}" ]; then
  while IFS= read -r line; do [ -n "$line" ] && SENDER_ENV+=(-E "$line"); done < "$ENVFILE"
fi
here=$(cd "$(dirname "$0")" && pwd)
desktop() { systemctl --user show "$DESKTOP_UNIT" -p MainPID -p NRestarts | tr '\n' ' '; }
view() { python3 "$here/cast_cycles.py" --url "ws://127.0.0.1:$PORT/ws" --unit "$DESKTOP_UNIT" --password-file "$CONFIG/test-password" --cycles 1 --hold-min "$1" --hold-max "$1" \
           --gap-min 0 --gap-max 0 2>/dev/null | grep -o '"frames": [0-9]*'; }
crashes=0 no_video=0
for round in $(seq 1 "$count"); do
  before=$(desktop)
  systemctl --user reset-failed $UNIT 2>/dev/null
  started=$(date +%s)
  systemd-run --user --quiet --unit $UNIT "${SENDER_ENV[@]}" --working-directory="$here" /usr/bin/python3 \
    "$here/sender_ws.py" --port "$PORT" --bind 127.0.0.1 --insecure-http --encoder va --codec hevc --bitrate 16000 \
    --wayland-display "$WAYLAND" --config-dir "$CONFIG"
  sleep 3
  if [ -n "$watching" ]; then
    # Still watching when the sender ends; the timeout stops the viewer's retries afterwards.
    timeout 12 python3 "$here/cast_cycles.py" --url "ws://127.0.0.1:$PORT/ws" --unit "$DESKTOP_UNIT" --password-file "$CONFIG/test-password" --cycles 1 \
      --hold-min 30 --hold-max 30 >/dev/null 2>&1 &
    sleep 4
    # The sender opens its screen cast when the first viewer comes; no cast means the viewer never got in.
    journalctl --user -u $UNIT --since "@$started" -o cat 2>/dev/null | grep -q "capturing through the portal" ||
      no_video=$((no_video + 1))
  else
    [ "$(view 3)" = '"frames": 0' ] && no_video=$((no_video + 1))
    sleep 1
  fi
  if [ "$signal" = KILL ]; then systemctl --user kill -s KILL $UNIT; else systemctl --user stop $UNIT; fi
  sleep 3   # a crash comes with the desktop's next frame
  wait
  if [ "$(desktop)" != "$before" ]; then
    crashes=$((crashes + 1))
    echo "round $round: desktop crashed"
    [ "$DESKTOP_UNIT" = hyprland-headless ] || break   # a private desktop is not restarted
    until [ "$(systemctl --user show "$DESKTOP_UNIT" -p ActiveState --value)" = active ]; do sleep 5; done
    sleep 5
  fi
done
echo "{\"rounds\": $count, \"signal\": \"$signal\", \"watching\": \"${watching:-no}\", \"crashes\": $crashes, \"roundsWithNoVideo\": $no_video}"
