"""CPU-only signalling control: decode the same colour patches with two different H.264 matrix tags in Chrome.

This is not a measurement of the VA converter, HEVC decoder or physical display. Run with
python -m unittest discover -s e2e/quality (CHROMIUM can name the headless Chrome binary).
"""
import base64
import pathlib
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
from test_input_chrome import CHROMIUM, ChromeTest, aiohttp

# Eight-bit limited BT.709: black, white, red, green, blue. Wide flat patches keep siting out of this check.
PATCHES = [(16, 128, 128), (235, 128, 128), (63, 102, 240), (173, 42, 26), (32, 240, 118)]
RGB = [(0, 0, 0), (255, 255, 255), (255, 0, 0), (0, 255, 0), (0, 0, 255)]
PAGE = """<!doctype html><script>
async function sample(encoded) {
  const data = Uint8Array.from(atob(encoded), c => c.charCodeAt(0));
  const ctx = new OffscreenCanvas(160, 32).getContext('2d', {willReadFrequently: true});
  let rgb, error;
  const decoder = new VideoDecoder({output(frame) {
    ctx.drawImage(frame, 0, 0); frame.close();
    rgb = Array.from({length: 5}, (_, i) => Array.from(ctx.getImageData(i * 32 + 16, 16, 1, 1).data).slice(0, 3));
  }, error(e) { error = e; }});
  decoder.configure({codec: 'avc1.42E01E', hardwareAcceleration: 'prefer-software'});
  decoder.decode(new EncodedVideoChunk({type: 'key', timestamp: 0, data}));
  await decoder.flush(); decoder.close();
  if (error) throw error;
  return rgb;
}
window.ready = true;
</script>"""


@unittest.skipUnless(CHROMIUM and aiohttp and shutil.which("ffmpeg"), "needs Chrome, aiohttp and ffmpeg with libx264")
class ColourInChrome(ChromeTest):
    FLAGS = ("--force-color-profile=srgb",)  # compare canvas RGB in a known output colour space

    @classmethod
    def prepare(cls, directory):
        (directory / "colour.html").write_text(PAGE)

    def test_patch_pixels_and_matrix_signal(self):
        # Encode once. Rewriting just the VUI for the negative control cannot change any coded picture samples.
        raw = b"".join(b"".join(bytes([p[k]]) * side for p in PATCHES) * side for k, side in enumerate((32, 16, 16)))
        cmd = ["ffmpeg", "-v", "error", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", "160x32", "-i", "pipe:0",
               "-vf", "setparams=range=limited:color_primaries=bt709:color_trc=bt709:colorspace=bt709",
               "-c:v", "libx264", "-profile:v", "baseline", "-level:v", "3.0", "-qp", "1",
               "-x264-params", "colorprim=bt709:transfer=bt709:colormatrix=bt709", "-f", "h264", "pipe:1"]
        picture = subprocess.run(cmd, input=raw, stdout=subprocess.PIPE, check=True).stdout
        other = subprocess.run(["ffmpeg", "-v", "error", "-f", "h264", "-i", "pipe:0", "-c:v", "copy", "-bsf:v",
                                "h264_metadata=matrix_coefficients=6", "-f", "h264", "pipe:1"], input=picture,
                               stdout=subprocess.PIPE, check=True).stdout
        self.go(self.chrome.goto("colour.html"))

        def sample(data):
            return self.go(self.chrome.js(f"sample('{base64.b64encode(data).decode()}')"))

        correct, wrong_matrix = sample(picture), sample(other)
        # Check the range with neutrals, then isolate the matrix effect by changing only its tag. Report the
        # colours, not a claim that the browser's colour-managed output is an exact RGB round trip.
        print(f"canvas RGB (black, white, red, green, blue): 709 {correct}; 601 tag only {wrong_matrix}")
        for got, expected in zip(correct[:2], RGB[:2], strict=True):
            self.assertLessEqual(max(abs(x - y) for x, y in zip(got, expected)), 3, (got, expected))
        for i, patch in enumerate(correct[2:]):
            self.assertGreater(patch[i] - max(patch[:i] + patch[i + 1:]), 200, patch)

        def rgb_error(patches):
            return sum(abs(x - y) for got, expected in zip(patches, RGB, strict=True) for x, y in zip(got, expected))

        self.assertLess(rgb_error(correct), rgb_error(wrong_matrix), (correct, wrong_matrix))
