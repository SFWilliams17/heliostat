#!/usr/bin/env python3
"""What the host spends over a stretch of time: CPU of the sender, the desktop and the capture services, GPU load.

    python3 idle_cost.py --sender-unit heliostat-crash --seconds 30 --label "no viewer"

CPU is a share of one core (100 = one core busy), read from /proc for every process of each systemd user unit.
GPU load is the driver's own figure (amdgpu's gpu_busy_percent), sampled twice a second. Everything else running on
the host shows up in the desktop's and the GPU's numbers, so compare runs taken close together.
"""
import argparse
import glob
import json
import os
import statistics
import subprocess
import time

TICKS = os.sysconf("SC_CLK_TCK")


def unit_pids(unit):
    out = subprocess.run(["systemctl", "--user", "show", unit, "-p", "ControlGroup", "--value"],
                         capture_output=True, text=True).stdout.strip()
    if not out:
        return []
    try:
        with open(f"/sys/fs/cgroup{out}/cgroup.procs", encoding="ascii") as f:
            return [int(line) for line in f if line.strip()]
    except OSError:
        return []


def cpu_ticks(pids, only=None):
    """CPU time used so far by these processes; `only` keeps those whose command name contains it."""
    total = 0
    for pid in pids:
        try:
            with open(f"/proc/{pid}/stat", encoding="ascii", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        name = text[text.index("(") + 1:text.rindex(")")]
        if only and only not in name:
            continue
        fields = text[text.rindex(")") + 2:].split()
        total += int(fields[11]) + int(fields[12])  # utime + stime
    return total


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sender-unit", default="heliostat")
    parser.add_argument("--seconds", type=float, default=30)
    parser.add_argument("--label", default="")
    args = parser.parse_args()
    groups = {
        "senderCpu": (unit_pids(args.sender_unit), None),
        "hyprlandCpu": (unit_pids("hyprland-headless"), "Hyprland"),
        "portalCpu": (unit_pids("xdg-desktop-portal-hyprland"), None),
        "pipewireCpu": (unit_pids("pipewire") + unit_pids("wireplumber"), None),
    }
    busy_files = glob.glob("/sys/class/drm/card*/device/gpu_busy_percent")
    start = {name: cpu_ticks(pids, only) for name, (pids, only) in groups.items()}
    began = time.monotonic()
    gpu = []
    while time.monotonic() - began < args.seconds:
        for path in busy_files[:1]:
            try:
                with open(path, encoding="ascii") as f:
                    gpu.append(int(f.read()))
            except (OSError, ValueError):
                pass
        time.sleep(0.5)
    elapsed = time.monotonic() - began
    result = {"label": args.label, "seconds": round(elapsed)}
    for name, (pids, only) in groups.items():
        result[name] = round((cpu_ticks(pids, only) - start[name]) / TICKS / elapsed * 100, 1)
    if gpu:
        result["gpuBusy"] = round(statistics.fmean(gpu), 1)
        result["gpuBusyMax"] = max(gpu)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
