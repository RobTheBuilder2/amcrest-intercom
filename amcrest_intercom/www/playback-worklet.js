// Playback: receives Float32 chunks (48 kHz mono) from main thread into a ring
// buffer, outputs continuously; emits silence on underrun (jitter smoothing).
class PlaybackWorklet extends AudioWorkletProcessor {
  constructor() {
    super();
    this._ring = new Float32Array(48000 * 2); // 2 s
    this._r = 0;
    this._w = 0;
    this._avail = 0;
    this._maxLag = 48000 * 0.4; // keep <= ~400 ms buffered to bound latency
    this.port.onmessage = (e) => {
      const data = e.data; // Float32Array
      for (let i = 0; i < data.length; i++) {
        if (this._avail < this._ring.length) {
          this._ring[this._w] = data[i];
          this._w = (this._w + 1) % this._ring.length;
          this._avail++;
        }
      }
      // clock-drift guard: if buffered audio grows past the cap, drop the
      // oldest samples so end-to-end latency can't creep upward.
      while (this._avail > this._maxLag) {
        this._r = (this._r + 1) % this._ring.length;
        this._avail--;
      }
    };
  }
  process(_inputs, outputs) {
    const out = outputs[0][0];
    for (let i = 0; i < out.length; i++) {
      if (this._avail > 0) {
        out[i] = this._ring[this._r];
        this._r = (this._r + 1) % this._ring.length;
        this._avail--;
      } else {
        out[i] = 0;
      }
    }
    return true;
  }
}
registerProcessor("playback-worklet", PlaybackWorklet);
