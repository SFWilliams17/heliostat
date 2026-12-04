// Heliostat trial: the input-delay test's spot check (input.js) for the <video> and ?render=canvas. The page sends a
// copy of each decoded frame while a move is under way; this worker reads the spot from it (render.js framePeak),
// so the page's own thread never waits for the GPU read-back.
import { framePeak } from './render.js';

onmessage = async ({ data: { frame, probe } }) => {
  const timestamp = frame.timestamp;
  try { postMessage({ timestamp, peak: await framePeak(frame, probe) }); }
  catch (e) { postMessage({ timestamp, peak: 0, error: String(e) }); }
};
