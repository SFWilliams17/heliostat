"""Input that arrives as datagrams: applied in order, once each, with nothing lost.

Why: over the WebSocket (TCP), one lost packet holds up every key and mouse move behind it until it is sent again.
As datagrams, a lost one is simply covered by the next, because each datagram from the page (datagram.js) carries:

- `p`, the pointer's latest state. Absolute position with its own counter `a` (latest wins), and relative motion as
  running totals `rx`, `ry` with counter `r`, so a lost datagram's motion is still in the next one's totals.
- `d`, every key, button, wheel and release event the host has not acknowledged yet, oldest first, each with its
  number `s` and the pointer state at that moment `p` (so a click lands where the pointer was when it was made).

The host answers each datagram with what it has applied so far, and the page sends again every few milliseconds
until everything is acknowledged, so the last event before the user stops (a key release) cannot be lost.

This is the path from the network to the host's keyboard and mouse, so nothing in a datagram is trusted: counters
must be whole numbers that fit the acknowledgement, positions and distances finite, and a message one of the known
kinds with fields of the right type. `receive` raises ValueError for a datagram it cannot read at all; a bad event
or pointer state inside a readable one is left out and counted in `rejected`.
"""

COUNTER_MAX = 0xFFFFFFFF    # the acknowledgement carries each counter as a u32
DISTANCE_MAX = 1 << 31      # no position, distance or running total is anywhere near this


def _counter(value):
    """value if it is a counter the page could have sent, else None."""
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= COUNTER_MAX:
        return value
    return None


def _number(value):
    """value if it is a finite number (JSON lets NaN, Infinity and 400-digit integers through), else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or not -DISTANCE_MAX <= value <= DISTANCE_MAX:
        return None
    return value


def _code(value):
    """A key or button code: a whole number, else None."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return _counter(value)


def checked(message):
    """An input message from the page with every field checked, as a new dict, or None if it is not one.

    Only the kinds input.js sends through here come out; anything else a datagram claims to be (an acknowledgement,
    a key frame request) has no business on this path."""
    if not isinstance(message, dict):
        return None
    kind = message.get("type")
    if kind == "pointer":
        x, y = _number(message.get("x")), _number(message.get("y"))
        if x is None or y is None:
            return None
        return {"type": "pointer", "x": x, "y": y, "probe": bool(message.get("probe"))}
    if kind in ("move", "wheel"):
        dx, dy = _number(message.get("dx", 0)), _number(message.get("dy", 0))
        if dx is None or dy is None:
            return None
        return {"type": kind, "dx": dx, "dy": dy}
    if kind in ("button", "key"):
        field = "button" if kind == "button" else "code"
        code, down = _code(message.get(field)), message.get("down")
        if code is None or not isinstance(down, bool):
            return None
        return {"type": kind, field: code, "down": down}
    if kind == "release":
        return {"type": "release"}
    return None


class InputReceiver:
    def __init__(self, apply):
        self.apply = apply          # takes the same messages as the WebSocket: {"type": "pointer", ...}
        self.discrete = 0           # last key/button/wheel/release event applied
        self.abs_seq = 0            # last absolute pointer position applied
        self.rel_seq = 0            # last relative motion total applied
        self.x = 0
        self.y = 0
        self.rx = 0.0
        self.ry = 0.0
        self.rejected = 0           # events and pointer states left out because a field was wrong

    def receive(self, payload):
        """Apply what is new in one datagram's payload. Returns (discrete, absolute, relative) applied so far."""
        if not isinstance(payload, dict):
            raise ValueError("input datagram is not an object")
        events = payload.get("d") or ()
        if not isinstance(events, (list, tuple)):
            raise ValueError("input datagram's events are not a list")
        for event in events:
            seq = _counter(event.get("s")) if isinstance(event, dict) else None
            if seq is None:
                raise ValueError("input event without a number")
            if seq <= self.discrete:
                continue            # already applied (a resend)
            if seq != self.discrete + 1:
                break               # an earlier event is missing; the page resends it first
            # Counted before it is applied: an event that is refused, or that fails in the compositor, must not come
            # back with every resend and hold up the ones behind it (the key release that follows, for one).
            self.discrete = seq
            message = checked(event.get("m"))
            if message is None:
                self.rejected += 1
                continue
            self._event(message, event.get("p"))
        self._pointer(payload.get("p"))
        return self.discrete, self.abs_seq, self.rel_seq

    def _event(self, message, p):
        """One key, button, wheel or release event, with the pointer where it was when the event was made."""
        earlier = self._pointer(p)
        # A datagram's newest pointer state gets here ahead of an event that did not fit in that datagram (the page
        # sends the oldest events first). A click or wheel step belongs at its own position: go back there for it.
        back = earlier is not None and message["type"] in ("button", "wheel")
        if back:
            self.apply({"type": "pointer", "x": earlier[0], "y": earlier[1], "probe": False})
        self.apply(message)
        if back:
            self.apply({"type": "pointer", "x": self.x, "y": self.y, "probe": False})

    def _pointer(self, p):
        """Apply what is new in one pointer state. Returns its absolute position when that is older than the one
        already applied and the pointer has not been moved relatively since; None otherwise."""
        if not p:
            return None
        if not isinstance(p, dict):
            self.rejected += 1
            return None
        a, r = _counter(p.get("a", 0)), _counter(p.get("r", 0))
        x, y = _number(p.get("x", 0)), _number(p.get("y", 0))
        rx, ry = _number(p.get("rx", 0)), _number(p.get("ry", 0))
        if None in (a, r, x, y, rx, ry):
            self.rejected += 1
            return None
        if a > self.abs_seq:
            self.abs_seq = a
            self.x, self.y = x, y
            self.apply({"type": "pointer", "x": x, "y": y, "probe": bool(p.get("pr"))})
        if r > self.rel_seq:
            self.rel_seq = r
            dx, dy = rx - self.rx, ry - self.ry
            self.rx, self.ry = rx, ry
            if dx or dy:
                self.apply({"type": "move", "dx": dx, "dy": dy})
        if 0 < a < self.abs_seq and r == self.rel_seq:
            return x, y
        return None
