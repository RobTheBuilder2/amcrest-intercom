# Amcrest Intercom — Home Assistant add-on

**Full-duplex two-way audio for Amcrest/Dahua doorbells (AD410 and similar) that
doesn't break the doorbell button** — hear the visitor continuously, hold to
talk, and the ring button keeps working except during the moments you're
actually talking (the same behavior as the vendor's phone app). Designed to run
**alongside Frigate without touching its streams**.

## The problem this solves

If you have an Amcrest AD410 (or similar Dahua-based doorbell) in Home
Assistant, you've probably discovered:

- go2rtc's RTSP backchannel (`#backchannel=1`) gives you talk audio, **but the
  doorbell button stops firing while any client holds that stream open** —
  documented by the go2rtc maintainer and reported for years with no fix
  ([go2rtc README](https://github.com/AlexxIT/go2rtc/blob/master/internal/rtsp/README.md),
  [go2rtc#1156](https://github.com/AlexxIT/go2rtc/issues/1156),
  [frigate#9085](https://github.com/blakeblackshear/frigate/issues/9085),
  [frigate-hass-card#1235](https://github.com/dermotduffy/frigate-hass-card/issues/1235)).
- The doorbell's own `postAudio` CGI (what Scrypted's "Amcrest" mode uses) is a
  dead end on recent AD410 firmware: the device **accepts the audio stream in
  every codec and silently discards it** — the speaker never plays. (Tested
  exhaustively on fw `1.000.00AC002`: G.711A and AAC at multiple rates,
  byte-for-byte Scrypted-equivalent requests, immediately after reboot, with
  Record Audio disabled. See also [scrypted#1071](https://github.com/koush/scrypted/issues/1071).)

## The architecture that works

Split the two directions onto paths that don't fight the button:

```
HEAR  (always on)                    TALK  (only while button held)
─────────────────                    ──────────────────────────────
doorbell audio.cgi?action=getAudio   browser mic ──WebSocket──► add-on
  (native HTTP, AAC/G.711 —            └─► live WAV stream on a LAN port
   auto-detected)                          ▲ pulled by go2rtc's publish API
      │ ffmpeg → PCM                       (POST /api/streams?dst=...&src=...)
      ▼                                        │
  WebSocket ──► browser                        ▼
  (button UNAFFECTED)                RTSP #backchannel=1 ──► doorbell speaker
                                     (button pauses while open — same as
                                      the vendor app — resumes on release)
```

- **Hearing never opens an RTSP connection**, so listening on a dashboard 24/7
  costs nothing and never blocks the button.
- **Talking opens the backchannel only for the duration of the press**, then
  tears it down. Both directions run simultaneously while talking — true
  full-duplex.
- **Frigate is untouched**: the add-on adds zero RTSP connections to the
  camera; recording continues through whatever go2rtc/Frigate setup you
  already have.

## Requirements

- Home Assistant OS / Supervised (this is a Supervisor **add-on**, not a HACS
  integration).
- An Amcrest/Dahua doorbell reachable on your LAN with HTTP digest auth
  (tested: **AD410**, firmware `1.000.00AC002`).
- **go2rtc** (standalone or the one inside Frigate ≥0.12) with API access, and
  a stream for your doorbell whose source has `#backchannel=1` (see below).
  Only needed for talk — without it the add-on runs hear-only.

## Installation

1. **Add this repository** in HA: Settings → Add-ons → Add-on Store → ⋮ →
   Repositories → paste this repo's GitHub URL.
2. Install **Amcrest Intercom**, then set its **Configuration**:

   | Option | Meaning |
   |---|---|
   | `doorbell_host` | Doorbell IP/hostname (e.g. `192.168.1.50`) |
   | `channel` | CGI channel, almost always `1` |
   | `username` / `password` | The doorbell's **local device** credentials (same ones your RTSP URL uses — *not* your Amcrest cloud login) |
   | `go2rtc_url` | go2rtc API base, e.g. `http://frigate-host:1984` |
   | `twoway_stream` | Name of the go2rtc stream that has the `#backchannel=1` source |
   | `lan_host` | Hostname/IP of your **HA machine** as reachable from the go2rtc host |
   | `lan_port` | Host port for the mic stream (default `8098`; must match the add-on's Network setting) |

3. **go2rtc prerequisite** (in go2rtc's own config — Frigate users: the
   `go2rtc:` section of Frigate's config):

   ```yaml
   streams:
     doorbell:          # your normal viewing/recording stream — NO backchannel,
                        # so the doorbell button keeps working
       - rtsp://user:pass@DOORBELL_IP/cam/realmonitor?channel=1&subtype=0#backchannel=0
     doorbell_twoway:   # talk-only stream; the add-on publishes mic audio here
       - rtsp://user:pass@DOORBELL_IP/cam/realmonitor?channel=1&subtype=0#backchannel=1
   ```

   Set the add-on's `twoway_stream` to `doorbell_twoway` (or whatever you name it).

4. Start the add-on. Open its **Web UI** (ingress) to test: Connect → hear the
   door; Start talking → your voice from the doorbell speaker.

## Dashboard card (example)

`card/amcrest-intercom-card.js` is an example Lovelace card: always-on doorbell
audio + a hold-to-talk button, meant to sit under a live video card. It is
provided as-is — install its prerequisites yourself:

1. Copy `card/amcrest-intercom-card.js` to `/config/www/`.
2. Register the resource: Settings → Dashboards → ⋮ → Resources → Add →
   `/local/amcrest-intercom-card.js` (JavaScript module).
3. Add to a dashboard (pairs nicely with any live-view camera card, e.g.
   [Advanced Camera Card](https://github.com/dermotduffy/advanced-camera-card) —
   point the video at your **non-backchannel** stream):

   ```yaml
   - type: custom:advanced-camera-card   # optional, install separately
     cameras:
       - camera_entity: camera.doorbell
         live_provider: go2rtc
         go2rtc:
           modes: [webrtc]
           stream: doorbell            # the #backchannel=0 stream!
   - type: custom:amcrest-intercom-card
     addon: XXXXXXXX_amcrest_intercom  # your installed add-on slug, see below
   ```

   The `addon` slug: add-ons installed from a repository get a hashed prefix —
   find yours in the add-on page URL (`.../hassio/addon/<slug>/info`). The card
   discovers the add-on's ingress URL at runtime via the Supervisor API, so it
   requires an **admin** HA user.

Browsers require HTTPS + a user gesture for microphone/audio: the card resumes
audio on your first tap and requests the mic only when you press talk.

## Known limitations (device firmware, not fixable here)

- **The doorbell button pauses while talk is active.** The device allows one
  owner of its audio session; the vendor app has the same behavior. It resumes
  within a second or two of releasing talk.
- Hear-audio codec is auto-detected (AAC/ADTS, G.711a, G.711u). If your model
  streams something else, open an issue with the add-on log's
  `Content-Type` line.
- The mic stream is served on a LAN port protected by an unguessable
  per-session token, without additional auth — standard LAN-trust model; don't
  port-forward it.

## Status

Works-for-me quality, tested on a single AD410 (fw `1.000.00AC002`) with
standalone go2rtc v1.9.10 + Frigate 0.17 on HAOS (Raspberry Pi 4). Issues and
PRs welcome, but support is best-effort.

## License

MIT
