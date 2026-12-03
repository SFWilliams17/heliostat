#!/usr/bin/env python3
"""Host cost and frame rate while the pointer moves all the time, without a browser.

Connects to sender_ws.py as one viewer, moves the pointer in a circle 250 times a second over that same connection,
and reports the frame rate, the host timings and the CPU used by the compositor and the sender over the window.
Use it to compare output refresh rates and encoders; host_bench.py measures a still screen.

    python3 motion_bench.py --seconds 15 --label "120 Hz va" --password-file ~/.config/heliostat/test-password

Add `?cursor=local` to --url to ask the sender for the local cursor (the capture then leaves the cursor out).
"""
import argparse
import asyncio
import glob
import json
import math
import os
import statistics
import subprocess
import time

import signed_in

TICK = os.sysconf("SC_CLK_TCK")
GPU_BUSY = glob.glob("/sys/class/drm/card*/device/gpu_busy_percent")  # AMD's driver only; others report none


def gpu_busy():
    try:
        with open(GPU_BUSY[0]) as f:
            return int(f.read())
    except (IndexError, OSError, ValueError):
        return None


def cpu_seconds(pattern):
    """CPU time used so far by the processes whose command line matches `pattern` (pgrep -f)."""
    pids = subprocess.run(["pgrep", "-f", pattern], capture_output=True, text=True).stdout.split()
    total = 0
    for pid in pids:
        try:
            with open(f"/proc/{pid}/stat") as f:
                fields = f.read().rsplit(")", 1)[1].split()
            total += (int(fields[11]) + int(fields[12])) / TICK
        except (FileNotFoundError, IndexError):
            pass
    return total


async def run(url, password_file, seconds, warmup, compositor="[H]yprland", sender="sender_ws[.]py"):
    reports, frames = [], 0
    async with await signed_in.connect(url, password_file) as ws:
        loop = asyncio.get_running_loop()

        async def move():
            step = 0
            while True:
                angle = step * 2 * math.pi / 250
                await ws.send(json.dumps({"type": "pointer", "x": int(960 + 300 * math.cos(angle)),
                                          "y": int(540 + 300 * math.sin(angle))}))
                step += 1
                await asyncio.sleep(0.004)

        mover = asyncio.create_task(move())
        start = loop.time() + warmup
        end = start + seconds
        cpu_before = None
        while (remaining := end - loop.time()) > 0:
            try:
                message = await asyncio.wait_for(ws.recv(), remaining)
            except asyncio.TimeoutError:
                break
            if loop.time() < start:
                continue
            if cpu_before is None:
                cpu_before = (time.monotonic(), cpu_seconds(compositor), cpu_seconds(sender))
            if isinstance(message, bytes):
                frames += 1
            else:
                data = json.loads(message)
                if data.get("type") == "host":
                    data["gpuBusy"] = gpu_busy()
                    reports.append(data)
        mover.cancel()
    elapsed = time.monotonic() - cpu_before[0]
    cpu = {"hyprland_pct": round(100 * (cpu_seconds(compositor) - cpu_before[1]) / elapsed),
           "sender_pct": round(100 * (cpu_seconds(sender) - cpu_before[2]) / elapsed)}
    return reports, frames / elapsed, cpu


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="ws://localhost:8082/ws")
    parser.add_argument("--password-file", default="",
                        help="sign in with the password in this file (sender started with --insecure-http)")
    parser.add_argument("--seconds", type=float, default=15)
    parser.add_argument("--warmup", type=float, default=3)
    parser.add_argument("--label", default="")
    parser.add_argument("--compositor-pattern", default="[H]yprland",
                        help="pgrep -f pattern for the compositor whose CPU is counted (when more than one runs)")
    parser.add_argument("--sender-pattern", default="sender_ws[.]py", help="the same for the sender")
    args = parser.parse_args()
    reports, fps, cpu = asyncio.run(run(args.url, args.password_file, args.seconds, args.warmup,
                                        args.compositor_pattern, args.sender_pattern))
    if not reports:
        raise SystemExit("no host reports received")
    sent = [r["sent"] for r in reports if "sent" in r]
    print(json.dumps({
        "label": args.label,
        "fps_sent": round(fps, 1),
        "fps_captured": round(statistics.fmean(r["capturedFps"] for r in reports), 1),
        "sent_avg": round(statistics.fmean(s["avg"] for s in sent), 2) if sent else None,
        "sent_p95": round(statistics.fmean(s["p95"] for s in sent), 2) if sent else None,
        "dropped_for_queue": sum(r.get("droppedForQueue", 0) for r in reports),
        "encoded_kbps": round(statistics.fmean(r.get("encodedKbps", 0) for r in reports)),
        **cpu,
        "gpu_busy_pct": round(statistics.fmean(busy)) if (busy := [r["gpuBusy"] for r in reports
                                                                   if r["gpuBusy"] is not None]) else None,
    }))


if __name__ == "__main__":
    main()
