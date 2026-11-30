// Heliostat trial: the audio thread's side of playback (audio.js has the rest).
//
// Decoded samples arrive from the page into a ring buffer. Playback runs TARGET ms behind the newest sample, so a
// packet that arrives a little late is still in time. The target adapts: every underrun (nothing left to play)
// raises it by 10 ms, and 10 s without one lowers it by 5 ms, down to MIN_MS. When the buffer runs far ahead of the
// target (a burst after a stall, or the host's clock running slightly fast), playback skips ahead to the target.
// For the audio delay test, an armed detector reports the audio clock time of the first loud sample played.
const START_MS = 20, MIN_MS = 20, MAX_MS = 150, STEP_UP_MS = 10, STEP_DOWN_MS = 5, CALM_SECONDS = 10;
const TRIM_OVER_MS = 20;
const CLICK_LEVEL = 0.1;   // the test click is a quiet 600 Hz tone at 0.2

class Player extends AudioWorkletProcessor {
  constructor() {
    super();
    this.size = sampleRate * 2;              // two seconds
    this.left = new Float32Array(this.size);
    this.right = new Float32Array(this.size);
    this.read = 0;                           // absolute sample counters; buffered = write - read
    this.write = 0;
    this.targetMs = START_MS;
    this.playing = false;
    this.underruns = 0;
    this.trimmedMs = 0;
    this.overflowMs = 0;
    this.lastChange = 0;
    this.lastReport = 0;
    this.armed = false;
    this.port.onmessage = (e) => {
      const m = e.data;
      if (m.type === 'samples') this.push(m.left, m.right);
      else if (m.type === 'arm') this.armed = true;
    };
  }

  push(left, right) {
    const n = left.length;
    if (this.write - this.read + n > this.size) {   // far too much queued (the page was in the background)
      const drop = this.write - this.read + n - this.size;
      this.read += drop;
      this.overflowMs += (drop / sampleRate) * 1000;
    }
    for (let i = 0; i < n; i++) {
      const at = (this.write + i) % this.size;
      this.left[at] = left[i];
      this.right[at] = right[i];
    }
    this.write += n;
  }

  report(force) {
    if (!force && currentTime - this.lastReport < 0.5) return;
    this.lastReport = currentTime;
    this.port.postMessage({ type: 'stats', stats: {
      bufferedMs: +(((this.write - this.read) / sampleRate) * 1000).toFixed(1), targetMs: this.targetMs,
      underruns: this.underruns, trimmedMs: Math.round(this.trimmedMs), overflowMs: Math.round(this.overflowMs),
      playing: this.playing } });
  }

  process(_inputs, outputs) {
    const out = outputs[0];
    const left = out[0], right = out[1] || out[0];
    const n = left.length;
    const target = Math.round((this.targetMs / 1000) * sampleRate);
    const buffered = this.write - this.read;
    if (!this.playing) {
      if (buffered < target) { left.fill(0); right.fill(0); this.report(); return true; }
      this.playing = true;
    }
    if (buffered > target + (TRIM_OVER_MS / 1000) * sampleRate) {
      const cut = buffered - target;
      this.read += cut;
      this.trimmedMs += (cut / sampleRate) * 1000;
    }
    if (this.write - this.read < n) {
      this.underruns++;
      this.playing = false;
      this.targetMs = Math.min(MAX_MS, this.targetMs + STEP_UP_MS);
      this.lastChange = currentTime;
      left.fill(0); right.fill(0);
      this.report(true);
      return true;
    }
    for (let i = 0; i < n; i++) {
      const at = (this.read + i) % this.size;
      left[i] = this.left[at];
      if (right !== left) right[i] = this.right[at];
    }
    if (this.armed) {
      for (let i = 0; i < n; i++) {
        if (Math.abs(left[i]) > CLICK_LEVEL) {
          this.armed = false;
          this.port.postMessage({ type: 'click', contextTime: currentTime + i / sampleRate });
          break;
        }
      }
    }
    this.read += n;
    if (currentTime - this.lastChange > CALM_SECONDS && this.targetMs > MIN_MS) {
      this.targetMs = Math.max(MIN_MS, this.targetMs - STEP_DOWN_MS);
      this.lastChange = currentTime;
    }
    this.report();
    return true;
  }
}

registerProcessor('heliostat-player', Player);
