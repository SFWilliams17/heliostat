#!/usr/bin/env python3
"""What really leaves the network interface, once a second: for tests on a shaped link (netem.sh).

    link_watch.py [--dev eth0] [--seconds 200] > link.jsonl

Each line: the time, kbit/s sent on the interface since the last line (everything on it, not only Heliostat), and
from the shaper if one is applied: packets and bytes waiting in its queue, and packets it has dropped so far.
Run as root in the container.
"""
import argparse
import json
import re
import subprocess
import time

parser = argparse.ArgumentParser()
parser.add_argument("--dev", default="eth0")
parser.add_argument("--seconds", type=float, default=200)
parser.add_argument("--every", type=float, default=1.0)
args = parser.parse_args()


def sent_bytes():
    with open(f"/sys/class/net/{args.dev}/statistics/tx_bytes") as f:
        return int(f.read())


def shaper():
    text = subprocess.run(["tc", "-s", "qdisc", "show", "dev", args.dev, "root"], capture_output=True, text=True).stdout
    out = {}
    found = re.search(r"dropped (\d+)", text)
    if "netem" in text and found:
        out["dropped"] = int(found.group(1))
        found = re.search(r"backlog (\d+)b (\d+)p", text)
        if found:
            out["queueBytes"], out["queuePackets"] = int(found.group(1)), int(found.group(2))
        found = re.search(r"rate (\S+)", text)
        out["rate"] = found.group(1) if found else None
    return out


start = last_at = time.time()
last = sent_bytes()
while last_at - start < args.seconds:
    time.sleep(max(0.0, last_at + args.every - time.time()))
    now, sent = time.time(), sent_bytes()
    print(json.dumps({"t": round(now, 3), "wireKbps": round((sent - last) * 8 / 1000 / (now - last_at)), **shaper()}),
          flush=True)
    last_at, last = now, sent
