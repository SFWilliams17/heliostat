# Colour, cursor and the click test

Notes for steps that need a measurement or a decision before more code. Nothing here has been measured on the rig.

## Colour

- `convert_only.sh` gives vapostproc and videoconvert the same BGRx picture, both asked for BT.709 limited range
  with MPEG-2 siting, and compares the raw planes. `colour_ref.py` adds a numpy reference at two sitings, so a
  gap that is only siting shows up as such. Run both at 1080p and 4K before deciding anything about vapostproc.
- `test_colour_chrome.py` shows headless Chrome honours the matrix tag in an H.264 stream: the same picture data
  renders red as (255,1,3) tagged BT.709 and (233,0,3) with the tag changed. HEVC on desktop Chrome is untested.
  So tagging the stream is the first fix; setting `colorSpace` on `decoder.configure()` would override the tag and
  hide a mismatch, so it is not done.
- The 1 ms budget: capture to encoded is 5.3 to 5.5 ms at 1080p in the results on file. A CPU conversion that
  costs 3 ms fails it on its own, and the portal path hands over `VAMemory` NV12, so there is no CPU frame to
  convert without giving up the DMA-BUF path. If no GPU path closes the gap, the choice is to accept the chroma
  loss or spend the milliseconds. Decide from the numbers above.

## The cursor does not come through this pipeline

`portal_capture.py` names `CURSOR_METADATA = 4`, but `start()` defaults to embedded and the sender never passes a
cursor mode. Cursor metadata is not a video buffer: `pipewiresrc` feeds `vapostproc` directly, the probes only see
buffers, and a reconfigure event is dropped before it reaches the source. Getting the cursor's shape and position
means a second PipeWire stream or a cursor parameter on the existing one, and checking whether `pipewiresrc`
forwards `SPA_META_Cursor` at all on GStreamer 1.26.

## The click-to-visible test needs a cursor-free target

The existing input test looks for the cursor in the video, and on the GPU path the host side never runs:
`check_probe` returns at once on a DMA-BUF frame. The small app that changes colour on click should report where
it drew, and the test should sample that rectangle, not a fixed fraction of the frame.

The corners only mean something with the scale the screen actually got. `screen_mode.py` rounds the mode so
Hyprland keeps the scale, and the page maps the pointer with `devicePixelRatio`; if those differ, the corners
miss. The host report now carries the mode asked for (`screen`); record what hyprctl settled on next to it.
