#!/usr/bin/env python3
"""Time how long a viewer goes without a picture when the desktop (Hyprland) crashes.

A signed-in viewer takes video from a test sender. Once frames flow, the script sends the desktop's main process
signal 11 (a crash), as the real fault does, and waits for frames to come back. The viewer stays connected if the
sender keeps its WebSocket, and connects again if not. It prints one line per crash: seconds from the kill until
the unit is active again and until the viewer has frames again (which needs the screen-cast portal back too).

Run it on the host as the desktop's user, against a sender started with --insecure-http on 127.0.0.1:

    python3 crash_recovery.py --url ws://127.0.0.1:8085/ws --password-file <file> --crashes 3

Every crash loses everything open on that desktop.
"""
import argparse
import asyncio
import json
import os
import signal
import subprocess
import time
import urllib.parse

import aiohttp
import websockets


def unit_state(unit):
    out = subprocess.run(["systemctl", "--user", "show", unit, "-p", "MainPID", "-p", "NRestarts", "-p", "ActiveState",
                          "-p", "SubState"], capture_output=True, text=True).stdout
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


class Viewer:
    """Keeps one viewer connected and notes when each frame arrives."""

    def __init__(self, url, headers):
        self.url, self.headers = url, headers
        self.last_frame = None      # monotonic time of the latest frame
        self.frames = 0
        self.connects = 0

    async def connect(self):
        try:
            return await websockets.connect(self.url, max_size=None, additional_headers=self.headers)
        except TypeError:  # websockets before 14 names it extra_headers
            return await websockets.connect(self.url, max_size=None, extra_headers=self.headers)

    async def run(self):
        while True:
            try:
                ws = await self.connect()
                self.connects += 1
                async with ws:
                    async for message in ws:
                        if isinstance(message, bytes) and message[0] == 1:
                            self.last_frame = time.monotonic()
                            self.frames += 1
                            # Acknowledge as the page does, so flow control sees a healthy viewer.
                            await ws.send(json.dumps({"type": "ack", "id": int.from_bytes(message[4:8], "little")}))
            except Exception as error:  # the sender may close the socket while the desktop is away
                print(json.dumps({"viewerError": str(error)[:120]}), flush=True)
            await asyncio.sleep(0.5)


async def wait_for_frames(viewer, seconds, timeout):
    """Wait until frames have kept coming for this long."""
    end = time.monotonic() + timeout
    start = None
    while time.monotonic() < end:
        fresh = viewer.last_frame is not None and time.monotonic() - viewer.last_frame < 0.5
        if fresh:
            start = start or time.monotonic()
            if time.monotonic() - start >= seconds:
                return True
        else:
            start = None
        await asyncio.sleep(0.1)
    return False


async def crash_once(args, viewer):
    before = unit_state(args.unit)
    pid = int(before["MainPID"])
    if before.get("ActiveState") != "active" or pid == 0:
        raise SystemExit(f"{args.unit} is not running: {before}")
    killed = time.monotonic()
    os.kill(pid, signal.SIGSEGV)
    gap_seen = None             # when the frames stopped
    unit_back = frames_back = None
    while time.monotonic() - killed < args.timeout:
        now = time.monotonic()
        state = unit_state(args.unit)
        if unit_back is None and state.get("ActiveState") == "active" and state.get("MainPID") not in ("0", str(pid)):
            unit_back = now - killed
        if gap_seen is None:
            if viewer.last_frame is None or now - viewer.last_frame > 1.0:
                gap_seen = viewer.last_frame or killed
        elif viewer.last_frame is not None and viewer.last_frame > gap_seen + 1.0:
            frames_back = viewer.last_frame - killed
        if frames_back is not None and unit_back is not None:
            break
        await asyncio.sleep(0.1)
    after = unit_state(args.unit)
    return {"label": args.label, "unitActiveAfter": unit_back and round(unit_back, 1),
            "framesAfter": frames_back and round(frames_back, 1),
            "restarts": int(after.get("NRestarts", 0)) - int(before.get("NRestarts", 0)),
            "viewerConnects": viewer.connects}


async def run(args):
    parts = urllib.parse.urlsplit(args.url)
    origin = f"http://{parts.netloc}"
    headers = {"Cookie": f"heliostat_session={await sign_in(origin, args.password_file)}", "Origin": origin}
    viewer = Viewer(args.url, headers)
    task = asyncio.create_task(viewer.run())
    results = []
    for n in range(args.crashes):
        if not await wait_for_frames(viewer, args.settle, args.timeout):
            raise SystemExit("no steady video before the crash")
        result = await crash_once(args, viewer)
        result["crash"] = n + 1
        print(json.dumps(result), flush=True)
        results.append(result)
        # Let the desktop settle (the unit may still restart once more) before the next crash.
        await asyncio.sleep(args.pause)
    task.cancel()
    print(json.dumps({"label": args.label, "framesAfter": [r["framesAfter"] for r in results],
                      "unitActiveAfter": [r["unitActiveAfter"] for r in results]}))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="ws://127.0.0.1:8085/ws")
    parser.add_argument("--password-file", required=True)
    parser.add_argument("--crashes", type=int, default=3)
    parser.add_argument("--settle", type=float, default=10, help="seconds of steady video before each crash")
    parser.add_argument("--pause", type=float, default=20, help="seconds to wait after video is back")
    parser.add_argument("--timeout", type=float, default=300, help="give up waiting after this many seconds")
    parser.add_argument("--unit", default="hyprland-headless")
    parser.add_argument("--label", default="")
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
