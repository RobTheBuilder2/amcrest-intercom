# Changelog

## 1.0.0 (2026-08-12)

Initial public release.

- Hear: doorbell native `getAudio` HTTP stream → browser (WebSocket + Web
  Audio), codec auto-detected (AAC/ADTS, G.711a, G.711u). Never opens RTSP —
  doorbell button unaffected while listening.
- Talk: browser mic → live WAV on a LAN port → go2rtc publish API →
  RTSP backchannel → doorbell speaker. Backchannel connected only during talk.
- Ingress web UI (test page) + example Lovelace card with hold-to-talk
  (`card/amcrest-intercom-card.js`).
- Fresh digest challenge per request (firmware rejects nonce reuse).
- Hear-only mode when go2rtc options are unset.
