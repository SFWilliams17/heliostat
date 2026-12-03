#!/usr/bin/env python3
"""Host side of the clipboard test (tools/clipboard-test.mjs): act as an app on the desktop.

    clipboard_probe.py copy     copies the text on stdin with wl-copy; prints when it started (the host's clock,
                                the same one clipboard.py stamps its messages with), the size and a hash
    clipboard_probe.py paste    prints the size, hash and types of what an app would paste now (wl-paste)

Needs the Debian package wl-clipboard, and WAYLAND_DISPLAY naming the compositor's socket.
"""
import hashlib
import json
import subprocess
import sys
import time


def main():
    if sys.argv[1:] == ["copy"]:
        data = sys.stdin.buffer.read()
        started = time.monotonic() * 1000
        # wl-copy leaves a child behind that holds the selection; give it nothing of ours to keep open.
        subprocess.run(["wl-copy"], input=data, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        print(json.dumps({"startMs": round(started, 2), "returnedMs": round(time.monotonic() * 1000, 2),
                          "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}))
    elif sys.argv[1:] == ["paste"]:
        pasted = subprocess.run(["wl-paste", "-n"], capture_output=True)
        types = subprocess.run(["wl-paste", "-l"], capture_output=True, text=True).stdout.split()
        print(json.dumps({"bytes": len(pasted.stdout), "sha256": hashlib.sha256(pasted.stdout).hexdigest(),
                          "types": types, "empty": pasted.returncode != 0}))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
