#!/usr/bin/env python3
"""Host-only input-to-capture test, without a browser.

Connects to sender_ws.py like a viewer, moves the pointer between two empty spots (the second move marked as a
probe), and collects the sender's own measurement: from injecting the move to the first captured frame showing the
cursor at the target. Needs the x264 path (frames in system memory) and input on.

    python3 host_probe.py --moves 60 --label "240 Hz"
"""
import argparse
import asyncio
import json
import random
import statistics

import signed_in

A, B = (500, 700), (1400, 700)


async def run(url, password_file, moves):
    results = []
    async with await signed_in.connect(url, password_file) as ws:
        async def collect():
            async for message in ws:
                if isinstance(message, str):
                    data = json.loads(message)
                    if data.get("type") == "host":
                        results.extend(data.get("probes", []))
        collector = asyncio.create_task(collect())
        await asyncio.sleep(2)
        for _ in range(moves):
            await ws.send(json.dumps({"type": "pointer", "x": A[0], "y": A[1]}))
            await asyncio.sleep(0.25 + random.random() * 0.1)
            await ws.send(json.dumps({"type": "pointer", "x": B[0], "y": B[1], "probe": True}))
            await asyncio.sleep(0.1)
        await asyncio.sleep(1.5)
        collector.cancel()
    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="ws://localhost:8082/ws")
    parser.add_argument("--password-file", default="",
                        help="sign in with the password in this file (sender started with --insecure-http)")
    parser.add_argument("--moves", type=int, default=60)
    parser.add_argument("--label", default="")
    args = parser.parse_args()
    results = asyncio.run(run(args.url, args.password_file, args.moves))
    values = sorted(r["injectToCaptureMs"] for r in results)
    if not values:
        raise SystemExit("no probe results (x264 path and input needed)")
    q = lambda p: values[min(len(values) - 1, int(len(values) * p))]
    print(json.dumps({"label": args.label, "found": f"{len(values)}/{args.moves}", "min": values[0], "p50": q(0.5),
                      "p95": q(0.95), "max": values[-1], "avg": round(statistics.fmean(values), 2),
                      "under5": sum(v < 5 for v in values)}))


if __name__ == "__main__":
    main()
