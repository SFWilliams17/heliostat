#!/usr/bin/env python3
"""Measure the host side of sender_ws.py without a browser.

Connects to the sender's WebSocket, throws the video away, and summarises the host timings the sender reports
once a second. Use it to compare host pipeline settings; confirm a winner in Chrome afterwards.

    python3 host_bench.py --seconds 20 --label "videoconvert n-threads=4"
"""
import argparse
import asyncio
import json
import statistics

import signed_in


async def run(url, password_file, seconds, warmup):
    reports, frames, bytes_in = [], 0, 0
    async with await signed_in.connect(url, password_file) as ws:
        loop = asyncio.get_running_loop()
        end = loop.time() + warmup + seconds
        start_counting = loop.time() + warmup
        while (remaining := end - loop.time()) > 0:
            try:
                message = await asyncio.wait_for(ws.recv(), remaining)
            except asyncio.TimeoutError:
                break
            if loop.time() < start_counting:
                continue
            if isinstance(message, bytes):
                frames += 1
                bytes_in += len(message)
            else:
                data = json.loads(message)
                if data.get("type") == "host":
                    reports.append(data)
    return reports, frames, bytes_in


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="ws://localhost:8082/ws")
    parser.add_argument("--password-file", default="",
                        help="sign in with the password in this file (sender started with --insecure-http)")
    parser.add_argument("--seconds", type=float, default=20)
    parser.add_argument("--warmup", type=float, default=3)
    parser.add_argument("--label", default="")
    args = parser.parse_args()

    reports, frames, bytes_in = asyncio.run(run(args.url, args.password_file, args.seconds, args.warmup))
    if not reports:
        raise SystemExit("no host reports received")

    def stage(name, key):
        values = [r[name][key] for r in reports if name in r]
        return round(statistics.fmean(values), 2) if values else None

    summary = {
        "label": args.label,
        "seconds": args.seconds,
        "fps_sent": round(frames / args.seconds, 1),
        "fps_captured": round(statistics.fmean(r["capturedFps"] for r in reports), 1),
        "kbps": round(bytes_in * 8 / args.seconds / 1000),
        "to_convert_avg": stage("toConvert", "avg"),
        "converted_avg": stage("converted", "avg"),
        "encoded_avg": stage("encoded", "avg"),
        "sent_avg": stage("sent", "avg"),
        "sent_p95": stage("sent", "p95"),
        "sent_max": max((r["sent"]["max"] for r in reports if "sent" in r), default=None),
        "dropped_for_queue": sum(r.get("droppedForQueue", 0) for r in reports),
    }
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
