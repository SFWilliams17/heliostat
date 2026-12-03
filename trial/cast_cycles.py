#!/usr/bin/env python3
"""Connect and disconnect a viewer many times and count how often the desktop (Hyprland) dies.

Each cycle opens the sender's WebSocket as a signed-in viewer, takes video for a while, and closes it. After each
cycle it asks systemd whether the desktop's unit still has the same main process; a new one is a crash (the unit
restarts itself). Run it on the host, against a sender started with --insecure-http on 127.0.0.1:

    python3 cast_cycles.py --url ws://127.0.0.1:8085/ws --password-file <file> --cycles 50
"""
import argparse
import asyncio
import json
import random
import subprocess
import time
import urllib.parse

import aiohttp
import websockets


def unit_state(unit):
    out = subprocess.run(["systemctl", "--user", "show", unit, "-p", "MainPID", "-p", "NRestarts", "-p", "ActiveState"],
                         capture_output=True, text=True).stdout
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


async def sign_in(origin, password_file):
    with open(password_file, encoding="utf-8") as f:
        password = f.read().strip()
    async with aiohttp.ClientSession() as session:
        async with session.post(f"{origin}/login", data={"password": password}, allow_redirects=False) as response:
            cookie = response.cookies.get("heliostat_session")
            if response.status != 302 or cookie is None:
                raise SystemExit(f"sign-in failed: HTTP {response.status}")
            return cookie.value


async def view(url, headers, seconds):
    """One viewer: returns how many video frames arrived."""
    frames = 0
    try:
        ws = await websockets.connect(url, max_size=None, additional_headers=headers)
    except TypeError:  # websockets before 14 names it extra_headers
        ws = await websockets.connect(url, max_size=None, extra_headers=headers)
    async with ws:
        loop = asyncio.get_running_loop()
        end = loop.time() + seconds
        while (remaining := end - loop.time()) > 0:
            try:
                message = await asyncio.wait_for(ws.recv(), remaining)
            except asyncio.TimeoutError:
                break
            if isinstance(message, bytes) and message[0] == 1:
                frames += 1
                # Acknowledge as the page does, so flow control sees a healthy viewer.
                await ws.send(json.dumps({"type": "ack", "id": int.from_bytes(message[4:8], "little")}))
    return frames


async def run(args):
    parts = urllib.parse.urlsplit(args.url)
    origin = f"http://{parts.netloc}"
    headers = {"Cookie": f"heliostat_session={await sign_in(origin, args.password_file)}", "Origin": origin}
    before = unit_state(args.unit)
    crashes, empty, total_frames, cycle = [], 0, 0, 0
    started = time.time()
    while cycle < args.cycles:
        hold = random.uniform(args.hold_min, args.hold_max)
        try:
            frames = await view(args.url, headers, hold)
        except Exception as error:  # the sender answers, but its capture may be gone after a crash
            frames = 0
            print(json.dumps({"error": str(error)[:120]}), flush=True)
        await asyncio.sleep(random.uniform(args.gap_min, args.gap_max))
        now = unit_state(args.unit)
        crashed = now.get("MainPID") != before.get("MainPID") or now.get("NRestarts") != before.get("NRestarts")
        if frames == 0 and not crashed:
            # No picture, so no screen cast ended: not a cycle. Happens while the desktop comes back after a crash.
            empty += 1
            if empty > args.cycles + 60:
                raise SystemExit("the sender gives no video")
            await asyncio.sleep(5)
            continue
        cycle += 1
        total_frames += frames
        if crashed:
            crashes.append(cycle)
            print(json.dumps({"cycle": cycle, "crash": True, "frames": frames, "hold": round(hold, 1)}), flush=True)
            waited = 0
            while unit_state(args.unit).get("ActiveState") != "active":  # the unit restarts the desktop
                await asyncio.sleep(5)
                waited += 5
                if waited > 300:  # a desktop that is not restarted (a private test one): stop here
                    raise SystemExit(json.dumps({"label": args.label, "stoppedAtCycle": cycle, "crashes": len(crashes)}))
            before = unit_state(args.unit)
        elif args.verbose:
            print(json.dumps({"cycle": cycle, "frames": frames, "hold": round(hold, 1)}), flush=True)
    print(json.dumps({"label": args.label, "cycles": args.cycles, "crashes": len(crashes), "crashCycles": crashes,
                      "triesWithNoVideo": empty, "frames": total_frames,
                      "seconds": round(time.time() - started)}))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="ws://127.0.0.1:8085/ws")
    parser.add_argument("--password-file", required=True)
    parser.add_argument("--cycles", type=int, default=50)
    parser.add_argument("--hold-min", type=float, default=3, help="shortest time a viewer stays, seconds")
    parser.add_argument("--hold-max", type=float, default=6, help="longest time a viewer stays, seconds")
    parser.add_argument("--gap-min", type=float, default=1, help="shortest pause before the next viewer, seconds")
    parser.add_argument("--gap-max", type=float, default=3, help="longest pause before the next viewer, seconds")
    parser.add_argument("--unit", default="hyprland-headless")
    parser.add_argument("--label", default="")
    parser.add_argument("--verbose", action="store_true")
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
