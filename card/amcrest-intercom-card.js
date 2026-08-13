/* amcrest-intercom-card
 *
 * Companion card for the Amcrest Intercom add-on. Auto-connects to the
 * add-on's WebSocket (via HA ingress) so doorbell audio ("hear") is always on
 * while the dashboard is open, and provides a hold-to-talk button that streams
 * the mic to the doorbell speaker (go2rtc backchannel) only while held.
 *
 * Config (all optional):
 *   type: custom:amcrest-intercom-card
 *   addon: 1a2b3c4d_amcrest_intercom  # add-on slug; auto-discovered if omitted
 *   title: Doorbell audio
 *
 * Requires an admin HA user (uses the Supervisor API to locate the add-on's
 * ingress URL and create an ingress session).
 */

const CAPTURE_WORKLET = `
class CaptureWorklet extends AudioWorkletProcessor {
  constructor() { super(); this._buf = new Float32Array(960); this._n = 0; }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    for (let i = 0; i < ch.length; i++) {
      this._buf[this._n++] = ch[i];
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
registerProcessor("aic-capture", CaptureWorklet);
`;

const PLAYBACK_WORKLET = `
class PlaybackWorklet extends AudioWorkletProcessor {
  constructor() {
    super();
    this._ring = new Float32Array(96000);
    this._r = 0; this._w = 0; this._avail = 0;
    this._maxLag = 19200; // ~400ms
    this.port.onmessage = (e) => {
      const d = e.data;
      for (let i = 0; i < d.length; i++) {
        if (this._avail < this._ring.length) {
          this._ring[this._w] = d[i];
          this._w = (this._w + 1) % this._ring.length;
          this._avail++;
        }
      }
      while (this._avail > this._maxLag) {
        this._r = (this._r + 1) % this._ring.length;
        this._avail--;
      }
    };
  }
  process(_i, outputs) {
    const out = outputs[0][0];
    for (let i = 0; i < out.length; i++) {
      if (this._avail > 0) {
        out[i] = this._ring[this._r];
        this._r = (this._r + 1) % this._ring.length;
        this._avail--;
      } else out[i] = 0;
    }
    return true;
  }
}
registerProcessor("aic-playback", PlaybackWorklet);
`;

function workletUrl(code) {
  return URL.createObjectURL(new Blob([code], { type: "application/javascript" }));
}

class AmcrestIntercomCard extends HTMLElement {
  static getStubConfig() { return {}; }

  setConfig(config) {
    this._config = { title: "Doorbell audio", ...config };
  }

  async _findAddonSlug() {
    if (this._config.addon) return this._config.addon;
    if (this._slug) return this._slug;
    // Auto-discover: installed add-on repositories prefix the slug with a
    // hash, so look for any installed add-on ending in "_amcrest_intercom"
    // (or the exact "amcrest_intercom" for a local install).
    const resp = await this._hass.callWS({
      type: "supervisor/api", method: "get", endpoint: "/addons",
    });
    const addons = (resp && (resp.addons || (resp.data && resp.data.addons))) || [];
    const hit = addons.find((a) => a.slug === "local_amcrest_intercom"
      || a.slug === "amcrest_intercom" || a.slug.endsWith("_amcrest_intercom"));
    if (!hit) throw new Error("Amcrest Intercom add-on not found — is it installed?");
    this._slug = hit.slug;
    return this._slug;
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._root) this._build();
  }

  getCardSize() { return 1; }

  _build() {
    this._root = this.attachShadow({ mode: "open" });
    this._root.innerHTML = `
      <style>
        :host { display: block; }
        .row { display:flex; align-items:center; gap:12px; padding:10px 14px;
          background: rgba(255,255,255,.10); backdrop-filter: blur(10px);
          border-radius: 14px; }
        .dot { width:9px; height:9px; border-radius:50%; background:#777; flex:0 0 auto; }
        .dot.on { background:#43a047; box-shadow:0 0 7px #43a047; }
        .dot.err { background:#e53935; }
        .lbl { font-size:13px; opacity:.8; flex:1 1 auto; min-width:0;
          white-space:nowrap; overflow:hidden; text-overflow:ellipsis;
          color: var(--primary-text-color, #fff); }
        button { border:none; border-radius:12px; padding:12px 18px; font-size:14px;
          font-weight:700; color:#fff; background:#2e7d32; cursor:pointer;
          flex:0 0 auto; touch-action:none; user-select:none; -webkit-user-select:none; }
        button.talking { background:#c62828; }
        button.busy { background:#ef6c00; }
        button:disabled { background:#555; opacity:.6; }
      </style>
      <div class="row">
        <div class="dot" id="dot"></div>
        <div class="lbl" id="lbl">Connecting audio…</div>
        <button id="ptt" disabled>🎙 Hold to talk</button>
      </div>`;
    this._dot = this._root.getElementById("dot");
    this._lbl = this._root.getElementById("lbl");
    this._ptt = this._root.getElementById("ptt");

    const down = (e) => { e.preventDefault(); this._talk(true); };
    const up = (e) => { e.preventDefault(); this._talk(false); };
    this._ptt.addEventListener("pointerdown", down);
    this._ptt.addEventListener("pointerup", up);
    this._ptt.addEventListener("pointercancel", up);
    this._ptt.addEventListener("pointerleave", up);

    this._talking = false;
    this._wantTalk = false;
    this._connect();

    // resume audio on any user interaction if the browser blocked autoplay
    this._resume = () => { if (this._ctx && this._ctx.state === "suspended") this._ctx.resume(); };
    window.addEventListener("pointerdown", this._resume, { passive: true });
  }

  disconnectedCallback() {
    this._closed = true;
    clearInterval(this._sessTimer);
    window.removeEventListener("pointerdown", this._resume);
    try { this._ws && this._ws.close(); } catch (e) {}
    try { this._mic && this._mic.getTracks().forEach((t) => t.stop()); } catch (e) {}
    try { this._ctx && this._ctx.close(); } catch (e) {}
    this._ws = this._ctx = this._mic = null;
  }

  connectedCallback() {
    if (this._root && this._closed) { this._closed = false; this._connect(); }
  }

  _status(txt, cls) {
    this._lbl.textContent = txt;
    this._dot.className = "dot" + (cls ? " " + cls : "");
  }

  async _ingressBase() {
    const slug = await this._findAddonSlug();
    const info = await this._hass.callWS({
      type: "supervisor/api", method: "get",
      endpoint: `/addons/${slug}/info`,
    });
    const url = (info && (info.ingress_url || (info.data && info.data.ingress_url))) || null;
    if (!url) throw new Error("add-on ingress not available");
    const sess = await this._hass.callWS({
      type: "supervisor/api", method: "post", endpoint: "/ingress/session",
    });
    const session = sess && (sess.session || (sess.data && sess.data.session));
    if (session) {
      document.cookie = `ingress_session=${session};path=/api/hassio_ingress/;SameSite=Strict` +
        (location.protocol === "https:" ? ";Secure" : "");
      clearInterval(this._sessTimer);
      this._sessTimer = setInterval(() => {
        this._hass.callWS({
          type: "supervisor/api", method: "post",
          endpoint: "/ingress/validate_session", data: { session },
        }).catch(() => {});
      }, 30000);
    }
    return url.endsWith("/") ? url : url + "/";
  }

  async _connect() {
    if (this._closed) return;
    try {
      this._status("Connecting audio…");
      const base = await this._ingressBase();

      if (!this._ctx) {
        this._ctx = new (window.AudioContext || window.webkitAudioContext)({ sampleRate: 48000 });
        await this._ctx.audioWorklet.addModule(workletUrl(PLAYBACK_WORKLET));
        await this._ctx.audioWorklet.addModule(workletUrl(CAPTURE_WORKLET));
        this._play = new AudioWorkletNode(this._ctx, "aic-playback",
          { numberOfInputs: 0, outputChannelCount: [1] });
        this._play.connect(this._ctx.destination);
      }
      if (this._ctx.state === "suspended") this._ctx.resume();

      const proto = location.protocol === "https:" ? "wss://" : "ws://";
      const ws = new WebSocket(proto + location.host + base + "ws");
      ws.binaryType = "arraybuffer";
      this._ws = ws;

      ws.onopen = () => {
        this._status(this._ctx.state === "suspended"
          ? "Audio ready — tap anywhere to unmute" : "Live — you can hear the door", "on");
        this._ptt.disabled = false;
      };
      ws.onmessage = (ev) => {
        if (typeof ev.data === "string") {
          let m; try { m = JSON.parse(ev.data); } catch (e) { return; }
          if (m.type === "talk") {
            this._talking = !!m.on;
            this._ptt.classList.toggle("talking", this._talking);
            this._ptt.classList.remove("busy");
            this._ptt.textContent = this._talking ? "🔴 Talking — release to stop" : "🎙 Hold to talk";
            this._status(this._talking ? "They can hear you" : "Live — you can hear the door", "on");
            // released before session finished starting -> stop now
            if (this._talking && !this._wantTalk) this._sendTalk(false);
          } else if (m.msg) this._status(m.msg, "err");
          return;
        }
        const i16 = new Int16Array(ev.data);
        const f32 = new Float32Array(i16.length);
        for (let i = 0; i < i16.length; i++) f32[i] = i16[i] / 0x8000;
        this._play.port.postMessage(f32);
      };
      ws.onclose = () => {
        this._ptt.disabled = true;
        if (!this._closed) {
          this._status("Reconnecting…", "err");
          setTimeout(() => this._connect(), 3000);
        }
      };
      ws.onerror = () => {};
    } catch (e) {
      this._status("Audio error: " + (e.message || e), "err");
      if (!this._closed) setTimeout(() => this._connect(), 5000);
    }
  }

  async _ensureMic() {
    if (this._mic) return;
    this._mic = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      video: false,
    });
    const src = this._ctx.createMediaStreamSource(this._mic);
    const cap = new AudioWorkletNode(this._ctx, "aic-capture", { numberOfOutputs: 0 });
    src.connect(cap);
    cap.port.onmessage = (ev) => {
      if (this._talking && this._ws && this._ws.readyState === WebSocket.OPEN) {
        this._ws.send(ev.data);
      }
    };
  }

  _sendTalk(on) {
    if (this._ws && this._ws.readyState === WebSocket.OPEN) {
      this._ws.send(JSON.stringify({ type: "talk", on }));
    }
  }

  async _talk(on) {
    this._wantTalk = on;
    if (!this._ws || this._ws.readyState !== WebSocket.OPEN) return;
    if (on && !this._talking) {
      try {
        this._ptt.classList.add("busy");
        this._ptt.textContent = "⏳ Connecting…";
        await this._ensureMic();
        if (!this._wantTalk) { this._ptt.classList.remove("busy"); this._ptt.textContent = "🎙 Hold to talk"; return; }
        this._sendTalk(true);
      } catch (e) {
        this._ptt.classList.remove("busy");
        this._ptt.textContent = "🎙 Hold to talk";
        this._status("Mic error: " + (e.message || e), "err");
      }
    } else if (!on && this._talking) {
      this._sendTalk(false);
    } else if (!on) {
      this._ptt.classList.remove("busy");
      this._ptt.textContent = "🎙 Hold to talk";
    }
  }
}

customElements.define("amcrest-intercom-card", AmcrestIntercomCard);
window.customCards = window.customCards || [];
window.customCards.push({
  type: "amcrest-intercom-card",
  name: "Amcrest Intercom Card",
  description: "Always-on doorbell audio + hold-to-talk via the amcrest_intercom add-on",
});
