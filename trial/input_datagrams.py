"""Input that arrives as datagrams: applied in order, once each, with nothing lost.

Why: over the WebSocket (TCP), one lost packet holds up every key and mouse move behind it until it is sent again.
As datagrams, a lost one is simply covered by the next, because each datagram from the page (datagram.js) carries:

- `p`, the pointer's latest state. Absolute position with its own counter `a` (latest wins), and relative motion as
  running totals `rx`, `ry` with counter `r`, so a lost datagram's motion is still in the next one's totals.
- `d`, every key, button, wheel and release event the host has not acknowledged yet, oldest first, each with its
  number `s` and the pointer state at that moment `p` (so a click lands where the pointer was when it was made).

The host answers each datagram with what it has applied so far, and the page sends again every few milliseconds
until everything is acknowledged, so the last event before the user stops (a key release) cannot be lost.
"""


# What a datagram may carry: input only. Anything else (size, clipboard, ...) goes over the signed-in WebSocket.
INPUT_TYPES = {"pointer", "move", "button", "wheel", "key", "release"}


class InputReceiver:
    def __init__(self, apply):
        self.apply = apply          # takes the same messages as the WebSocket: {"type": "pointer", ...}
        self.discrete = 0           # last key/button/wheel/release event applied
        self.abs_seq = 0            # last absolute pointer position applied
        self.rel_seq = 0            # last relative motion total applied
        self.rx = 0.0
        self.ry = 0.0

    def receive(self, payload):
        """Apply what is new in one datagram's payload. Returns (discrete, absolute, relative) applied so far."""
        for event in payload.get("d") or ():
            seq = int(event["s"])
            if seq <= self.discrete:
                continue            # already applied (a resend)
            if seq != self.discrete + 1:
                break               # an earlier event is missing; the page resends it first
            # An event that fails to apply is counted as applied all the same: left unacknowledged, the page
            # would resend it forever and every later key and click would wait behind it.
            self.discrete = seq
            try:
                self._pointer(event.get("p"))
                message = event["m"]
                if isinstance(message, dict) and message.get("type") in INPUT_TYPES:
                    self.apply(message)
            except Exception as error:
                print(f"input: event {seq} not applied: {error!r}", flush=True)
        self._pointer(payload.get("p"))
        return self.discrete, self.abs_seq, self.rel_seq

    def _pointer(self, p):
        if not p:
            return
        if int(p.get("a", 0)) > self.abs_seq:
            self.abs_seq = int(p["a"])
            self.apply({"type": "pointer", "x": p["x"], "y": p["y"], "w": p.get("w"), "h": p.get("h"),
                        "probe": bool(p.get("pr"))})
        if int(p.get("r", 0)) > self.rel_seq:
            self.rel_seq = int(p["r"])
            dx, dy = p["rx"] - self.rx, p["ry"] - self.ry
            self.rx, self.ry = p["rx"], p["ry"]
            if dx or dy:
                self.apply({"type": "move", "dx": dx, "dy": dy})
