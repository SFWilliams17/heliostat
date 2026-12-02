"""One clock for the timestamps the page gets, so video and sound can be compared (lip sync).

Video and sound come from separate pipelines, each with its own base time, and the capture's clock need not be
the system clock (pipewiresrc can provide its own). A buffer's running time is mapped once onto the host's
monotonic clock: how long ago it was captured, by the pipeline's clock, taken from time.monotonic_ns() read at the
same moment. After that the offset is fixed, so the steps between timestamps are the pipeline's own. Timestamps
are microseconds since EPOCH_NS, which every stream in the process shares.
"""
import time

EPOCH_NS = time.monotonic_ns()


class Anchor:
    """Running time of one pipeline as microseconds since EPOCH_NS. A different pipeline (the screen's capture
    was replaced) is anchored again; reset() when the same pipeline starts again."""

    def __init__(self):
        self.offset_ns = None
        self.pipe = None

    def reset(self):
        self.offset_ns = None

    def us(self, pipe, running_ns):
        """None when the pipeline has no clock yet; the caller then keeps its own figure."""
        if pipe is not self.pipe:
            self.offset_ns, self.pipe = None, pipe
        if self.offset_ns is None:
            clock = pipe.get_clock() if pipe is not None else None
            if clock is None:
                return None
            age_ns = max(0, clock.get_time() - pipe.get_base_time() - running_ns)
            self.offset_ns = time.monotonic_ns() - age_ns - running_ns
        return (self.offset_ns + running_ns - EPOCH_NS) / 1000.0
