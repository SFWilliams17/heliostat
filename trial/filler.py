"""Take filler data out of an encoded frame before it is sent.

An encoder in constant bitrate pads a frame that came out smaller than its share of the bitrate with filler data
(NAL unit type 12 in H.264, 38 in HEVC), so the stream's rate stays constant for a decoder's buffer model. The VA
encoders on the Radeon 780M do this a lot: scrolling a web page at 16 Mbit/s sent 9.3 Mbit/s, 71 percent of it
filler, and a still picture's refinement frames came out at exactly one frame's budget each (docs/baseline.md,
"Still screen"). Filler carries no picture and every decoder skips it; Chrome decodes from what arrives, with no
buffer model to keep full. So it is taken out here. NVENC and Intel's encoders pad in constant bitrate as well when
asked to (NVENC's filler data option, VA's bit stuffing flag); x264 adds filler only with nal-hrd=cbr, which the
sender does not set.

Frames are Annex B: each NAL unit starts with 00 00 01, or 00 00 00 01. A filler NAL unit is all 0xFF after its
header up to the closing 0x80, so it never contains a start code of its own.
"""
FILLER_TYPE = {"h264": 12, "hevc": 38}
# The bytes after a start code that open a filler NAL unit: H.264 nal_ref_idc 0, type 12; HEVC type 38, layer 0,
# temporal id 1 (the HEVC header's second byte is not checked: any filler is filler).
_MARK = {"h264": b"\x00\x00\x01\x0c", "hevc": b"\x00\x00\x01\x4c"}


def _nal_type(codec, byte):
    return (byte & 0x1F) if codec == "h264" else (byte >> 1) & 0x3F


def strip_filler(frame, codec):
    """The frame without its filler NAL units. A frame with none is returned as it is. `codec` is the sender's
    name for the stream: "h264", "hevc", or a variant such as "h264-444" (same NAL syntax as its base)."""
    codec = codec.split("-")[0]
    if _MARK[codec] not in frame:   # the usual case, checked at C speed
        return frame
    filler = FILLER_TYPE[codec]
    # Where each NAL unit's start code begins (the zero before 00 00 01 of a four-byte one) and where its header is.
    units = []
    at = frame.find(b"\x00\x00\x01")
    while at >= 0:
        begin = at - 1 if at > 0 and frame[at - 1] == 0 and (not units or at - 1 >= units[-1][1]) else at
        units.append((begin, at + 3))
        at = frame.find(b"\x00\x00\x01", at + 3)
    if not units:
        return frame
    kept = [frame[:units[0][0]]]
    for i, (begin, header) in enumerate(units):
        end = units[i + 1][0] if i + 1 < len(units) else len(frame)
        if header < len(frame) and _nal_type(codec, frame[header]) == filler:
            continue
        kept.append(frame[begin:end])
    return b"".join(kept)
