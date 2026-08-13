# Amcrest Intercom

Full-duplex two-way audio for Amcrest/Dahua doorbells that keeps the doorbell
button working. Hear via the doorbell's native HTTP audio API; talk via a
go2rtc backchannel that connects only while talking. See the repository README
for architecture and the required go2rtc stream setup.

## Options

| Option | Required | Description |
|---|---|---|
| `doorbell_host` | yes | Doorbell IP or hostname on your LAN |
| `channel` | no | CGI channel (default `1`) |
| `username` | yes | Doorbell **local device** username (usually `admin`) |
| `password` | yes | Doorbell local device password — NOT your Amcrest cloud login |
| `go2rtc_url` | for talk | go2rtc API base URL, e.g. `http://frigate-host:1984` |
| `twoway_stream` | for talk | go2rtc stream name whose source ends in `#backchannel=1` |
| `lan_host` | for talk | Hostname/IP of this HA machine, as reachable from the go2rtc host |
| `lan_port` | for talk | Host port for the mic stream (default `8098`; must match the Network setting) |

Leave `go2rtc_url`/`lan_host` empty to run hear-only.

## go2rtc prerequisite (talk)

```yaml
streams:
  doorbell:
    - rtsp://user:pass@DOORBELL_IP/cam/realmonitor?channel=1&subtype=0#backchannel=0
  doorbell_twoway:
    - rtsp://user:pass@DOORBELL_IP/cam/realmonitor?channel=1&subtype=0#backchannel=1
```

## Testing

Open the add-on Web UI (ingress): **Connect** = hear the doorbell;
**Start talking** = your voice out of the doorbell speaker. The doorbell's
ring button pauses while talk is active (device firmware behavior — the vendor
app does the same) and resumes when you stop.

## Troubleshooting

- `getAudio 401` in the log → wrong `username`/`password` (use the device
  credentials from your RTSP URL, not the cloud account).
- `talk: go2rtc never connected to the mic stream` → from the go2rtc host,
  `curl http://LAN_HOST:LAN_PORT/health` must respond; check `go2rtc_url`, the
  `twoway_stream` name, and that its source has `#backchannel=1`.
- Talking works once then stops / no audio at the door → some firmware wedges
  its audio session; reboot the doorbell and, in the Amcrest app, try
  disabling "Record Audio".
