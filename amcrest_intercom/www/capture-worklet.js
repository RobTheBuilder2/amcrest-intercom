// Mic capture: 48 kHz mono Float32 in -> buffer ~20 ms -> Int16 PCM posted to main thread.
class CaptureWorklet extends AudioWorkletProcessor {
  constructor() {
    super();
    this._buf = new Float32Array(960); // 20 ms @ 48 kHz
    this._n = 0;
    this._muted = false;
    this.port.onmessage = (e) => { if (e.data && e.data.mute !== undefined) this._muted = e.data.mute; };
  }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    for (let i = 0; i < ch.length; i++) {
      this._buf[this._n++] = this._muted ? 0 : ch[i];
      if (this._n === this._buf.length) {
        const pcm = new Int16Array(this._buf.length);
        for (let j = 0; j < pcm.length; j++) {
          let s = Math.max(-1, Math.min(1, this._buf[j]));
          pcm[j] = s < 0 ? s * 0x8000 : s * 0x7fff;
        }
        this.port.postMessage(pcm.buffer, [pcm.buffer]);
        this._n = 0;
      }
    }
    return true;
  }
}
registerProcessor("capture-worklet", CaptureWorklet);
