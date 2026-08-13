"""
Amcrest/Dahua doorbell full-duplex intercom bridge.

hear (always on while a client is connected):
    doorbell GET /cgi-bin/audio.cgi?action=getAudio  ->  ffmpeg  ->  PCM 48k
    -> WebSocket -> browser. Native HTTP path: no RTSP connection is opened,
    so the doorbell's ring button keeps working while you listen.
    The stream codec (AAC / G.711a / G.711u) is auto-detected.

talk (only while the talk button is held / toggled on):
    browser mic PCM -> WebSocket -> this add-on serves it as a live WAV stream
    on a LAN port -> go2rtc publish API
    (POST /api/streams?dst=<twoway_stream>&src=ffmpeg:<mic url>#audio=pcma)
    -> go2rtc opens the doorbell's RTSP backchannel -> doorbell speaker.

    While the backchannel session is open the doorbell's ring button pauses —
    the same behavior as the vendor phone app — and resumes when talk stops.

Why not the doorbell's own postAudio CGI for talk? On tested AD410 firmware
(1.000.00AC002) the device accepts postAudio streams in every codec and
silently discards them — the speaker never plays. The RTSP backchannel is the
only LAN path that actually plays audio. See the project README for details.
"""

import asyncio
import hashlib
import json
import os
import secrets
import sys
from urllib.parse import quote

from aiohttp import ClientSession, ClientTimeout, WSMsgType, web

PIPE = asyncio.subprocess.PIPE

# ---------------------------------------------------------------- config
OPTS = {}
try:
    with open("/data/options.json", encoding="utf-8") as fh:
        OPTS = json.load(fh)
except (FileNotFoundError, json.JSONDecodeError):
    pass


def opt(name, default):
    return os.environ.get(name.upper(), OPTS.get(name, default))


HOST = opt("doorbell_host", "")
CHANNEL = int(opt("channel", 1))
USER = opt("username", "admin")
PASSWORD = opt("password", "")
GO2RTC_URL = str(opt("go2rtc_url", "")).rstrip("/")
TWOWAY_STREAM = opt("twoway_stream", "doorbell_twoway")
LAN_HOST = opt("lan_host", "")
PORT = 8099
LAN_PORT = int(opt("lan_port", 8098))

GET_URI = f"/cgi-bin/audio.cgi?action=getAudio&httptype=singlepart&channel={CHANNEL}"


def log(*a):
    print("[intercom]", *a, file=sys.stdout, flush=True)


# ---------------------------------------------------------------- HTTP digest auth
def _md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()


def _parse_challenge(header: str) -> dict:
    out = {}
    if not header:
        return out
    header = header.split(" ", 1)[1] if " " in header else header
    for item in header.split(","):
        k, _, v = item.strip().partition("=")
        out[k.strip()] = v.strip().strip('"')
    return out


def _digest_header(method: str, uri: str, ch: dict,
                   nc="00000001", cnonce="24a8f3b0c1e5") -> str:
    realm = ch.get("realm", "")
    nonce = ch.get("nonce", "")
    qop = ch.get("qop")
    ha1 = _md5(f"{USER}:{realm}:{PASSWORD}")
    ha2 = _md5(f"{method}:{uri}")
    if qop:
        qop = qop.split(",")[0].strip()
        resp = _md5(f"{ha1}:{nonce}:{nc}:{cnonce}:{qop}:{ha2}")
    else:
        resp = _md5(f"{ha1}:{nonce}:{ha2}")
    h = (f'Digest username="{USER}", realm="{realm}", nonce="{nonce}", '
         f'uri="{uri}", response="{resp}"')
    if ch.get("opaque"):
        h += f', opaque="{ch["opaque"]}"'
    if qop:
        h += f', qop={qop}, nc={nc}, cnonce="{cnonce}"'
    return h


async def _challenge(session: ClientSession) -> dict:
    """Fetch a FRESH digest challenge per request. Tested Dahua/Amcrest
    firmware rejects nonce reuse across requests with incrementing nc."""
    try:
        async with session.get(f"http://{HOST}{GET_URI}") as resp:
            if resp.status == 401:
                return _parse_challenge(resp.headers.get("WWW-Authenticate", ""))
            log("unexpected challenge status:", resp.status)
    except Exception as exc:  # noqa: BLE001
        log("challenge error:", exc)
    return {}


# ---------------------------------------------------------------- receive (hear)
def _detect_input_args(content_type: str, head: bytes) -> list:
    """Pick ffmpeg input args for the getAudio stream.

    Different Amcrest/Dahua models/firmwares stream different codecs here:
    AD410 (fw 1.000.00AC002) sends AAC/ADTS; many others send G.711.
    """
    ct = (content_type or "").lower()
    if "aac" in ct:
        return ["-f", "aac"]
    if "g.711u" in ct or "mulaw" in ct or "pcmu" in ct:
        return ["-f", "mulaw", "-ar", "8000", "-ac", "1"]
    if "g.711a" in ct or "alaw" in ct or "pcma" in ct:
        return ["-f", "alaw", "-ar", "8000", "-ac", "1"]
    # No/unknown Content-Type: sniff for an ADTS sync word (0xFFFx).
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xF0) == 0xF0:
        return ["-f", "aac"]
    log(f"unknown audio format (Content-Type={content_type!r}, "
        f"head={head[:4].hex()}), defaulting to G.711a")
    return ["-f", "alaw", "-ar", "8000", "-ac", "1"]


async def receive_loop(ws: web.WebSocketResponse, session: ClientSession):
    ch = await _challenge(session)
    url = f"http://{HOST}{GET_URI}"
    headers = {"Authorization": _digest_header("GET", GET_URI, ch)} if ch else {}
    proc = None
    try:
        async with session.get(url, headers=headers) as resp:
            if resp.status != 200:
                log("getAudio HTTP", resp.status)
                if not ws.closed:
                    await ws.send_str(json.dumps(
                        {"type": "error",
                         "msg": f"getAudio {resp.status} — check doorbell "
                                "host/credentials in the add-on options"}))
                return

            head = await resp.content.read(4)
            in_args = _detect_input_args(resp.headers.get("Content-Type"), head)
            log("hear: stream open; Content-Type:",
                resp.headers.get("Content-Type"), "-> ffmpeg", " ".join(in_args))

            # ffmpeg: doorbell codec (stdin) -> PCM s16le 48k mono (stdout)
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg", "-hide_banner", "-loglevel", "error",
                "-fflags", "nobuffer", *in_args, "-i", "pipe:0",
                "-f", "s16le", "-ar", "48000", "-ac", "1", "pipe:1",
                stdin=PIPE, stdout=PIPE, stderr=asyncio.subprocess.DEVNULL)
            proc.stdin.write(head)

            async def http_to_ffmpeg():
                try:
                    async for chunk in resp.content.iter_chunked(2048):
                        if proc.stdin.is_closing():
                            break
                        proc.stdin.write(chunk)
                        await proc.stdin.drain()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    log("hear: http ended:", exc)
                finally:
                    if not proc.stdin.is_closing():
                        proc.stdin.close()

            async def ffmpeg_to_ws():
                try:
                    while not ws.closed:
                        data = await proc.stdout.read(3840)
                        if not data:
                            break
                        await ws.send_bytes(data)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    log("hear: ws ended:", exc)

            await asyncio.gather(http_to_ffmpeg(), ffmpeg_to_ws())
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        log("hear: receive loop error:", exc)
    finally:
        if proc is not None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass


# ---------------------------------------------------------------- talk sessions
# token -> {"q": Queue of PCM chunks (None = end), "connected": Event set when
#           go2rtc's ffmpeg connects to the mic stream, "post": bg publish task}
TALK_SESSIONS: dict[str, dict] = {}


def _wav_header() -> bytes:
    """Streaming WAV header (s16le 48k mono) with a max-size data chunk."""
    import struct
    byte_rate = 48000 * 2
    return (b"RIFF" + struct.pack("<I", 0xFFFFFFF0) + b"WAVE"
            + b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, 48000, byte_rate, 2, 16)
            + b"data" + struct.pack("<I", 0xFFFFFFF0))


async def mic_stream(request: web.Request):
    """Live WAV stream of the phone mic; go2rtc's ffmpeg pulls this URL.
    Reachable only via an unguessable per-session token on the LAN port."""
    token = request.match_info["token"]
    sess = TALK_SESSIONS.get(token)
    if sess is None:
        raise web.HTTPNotFound()
    resp = web.StreamResponse(headers={"Content-Type": "audio/wav"})
    resp.enable_chunked_encoding()
    await resp.prepare(request)
    await resp.write(_wav_header())
    log("talk: go2rtc connected to mic stream", token[:6])
    sess["connected"].set()
    try:
        while True:
            chunk = await sess["q"].get()
            if chunk is None:
                break
            await resp.write(chunk)
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    finally:
        log("talk: mic stream closed", token[:6])
    return resp


def _mic_src(token: str) -> str:
    # pcma = G.711a, the codec Dahua/Amcrest backchannels negotiate
    return f"ffmpeg:http://{LAN_HOST}:{LAN_PORT}/mic/{token}#audio=pcma"


async def talk_start(session: ClientSession, token: str) -> bool:
    """Kick off the go2rtc publish in the background and wait for go2rtc to
    connect to our mic stream. The publish POST does NOT return until the talk
    session ends, so it must never be awaited inline."""
    sess = TALK_SESSIONS[token]
    src = _mic_src(token)
    url = (f"{GO2RTC_URL}/api/streams?dst={quote(TWOWAY_STREAM)}"
           f"&src={quote(src, safe='')}")

    async def bg_post():
        try:
            async with session.post(url) as resp:
                body = (await resp.text())[:200]
                log("talk: go2rtc publish finished ->", resp.status, body)
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            log("talk: go2rtc publish ended:", exc)

    sess["post"] = asyncio.create_task(bg_post())
    try:
        await asyncio.wait_for(sess["connected"].wait(), timeout=6)
        return True
    except asyncio.TimeoutError:
        log("talk: go2rtc never connected to the mic stream — check go2rtc_url,"
            " lan_host/lan_port reachability from the go2rtc host, and that"
            f" stream '{TWOWAY_STREAM}' exists with a #backchannel=1 source")
        return False


async def talk_stop(session: ClientSession, token: str):
    sess = TALK_SESSIONS.pop(token, None)
    if sess is not None:
        try:
            sess["q"].put_nowait(None)
        except asyncio.QueueFull:
            pass
    src = _mic_src(token)
    try:
        async with session.delete(
                f"{GO2RTC_URL}/api/streams?src={quote(src, safe='')}") as resp:
            log("talk: go2rtc unpublish ->", resp.status)
    except Exception as exc:  # noqa: BLE001
        log("talk: go2rtc unpublish failed:", exc)
    if sess is not None and sess.get("post") is not None:
        sess["post"].cancel()


# ---------------------------------------------------------------- websocket bridge
async def ws_handler(request: web.Request):
    ws = web.WebSocketResponse(max_msg_size=0, heartbeat=30)
    await ws.prepare(request)
    log("client connected")

    session = ClientSession(timeout=ClientTimeout(total=None, sock_connect=8))
    rx = asyncio.create_task(receive_loop(ws, session))
    talk_token = None
    try:
        async for msg in ws:
            if msg.type == WSMsgType.BINARY:
                if talk_token:
                    sess = TALK_SESSIONS.get(talk_token)
                    if sess is not None and not sess["q"].full():
                        sess["q"].put_nowait(msg.data)
            elif msg.type == WSMsgType.TEXT:
                try:
                    cmd = json.loads(msg.data)
                except json.JSONDecodeError:
                    continue
                if cmd.get("type") == "talk":
                    if cmd.get("on") and talk_token is None:
                        if not GO2RTC_URL or not LAN_HOST:
                            await ws.send_str(json.dumps(
                                {"type": "talk", "on": False,
                                 "msg": "talk not configured: set go2rtc_url "
                                        "and lan_host in the add-on options"}))
                            continue
                        talk_token = secrets.token_hex(8)
                        TALK_SESSIONS[talk_token] = {
                            "q": asyncio.Queue(maxsize=400),
                            "connected": asyncio.Event(),
                            "post": None,
                        }
                        ok = await talk_start(session, talk_token)
                        if not ok:
                            await talk_stop(session, talk_token)
                            talk_token = None
                        await ws.send_str(json.dumps(
                            {"type": "talk", "on": bool(talk_token),
                             "msg": "" if talk_token else
                                    "talk failed — see add-on log"}))
                    elif not cmd.get("on") and talk_token is not None:
                        await talk_stop(session, talk_token)
                        talk_token = None
                        await ws.send_str(json.dumps({"type": "talk", "on": False}))
            elif msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                break
    finally:
        log("client disconnected")
        if talk_token is not None:
            await talk_stop(session, talk_token)
        rx.cancel()
        await asyncio.gather(rx, return_exceptions=True)
        await session.close()
    return ws


async def index(_request):
    # no-store: HA companion-app webviews aggressively cache ingress pages
    return web.FileResponse("/app/www/index.html",
                            headers={"Cache-Control": "no-store, must-revalidate"})


async def health(_request):
    return web.json_response({"ok": True, "host": HOST, "go2rtc": GO2RTC_URL,
                              "twoway": TWOWAY_STREAM})


def main():
    missing = [n for n, v in (("doorbell_host", HOST), ("password", PASSWORD))
               if not v]
    if missing:
        log("WARNING: required option(s) not configured:", ", ".join(missing))
    if not GO2RTC_URL or not LAN_HOST:
        log("NOTE: go2rtc_url/lan_host not set — hear-only mode (talk disabled)")
    log(f"starting: doorbell={HOST or '<unset>'} go2rtc={GO2RTC_URL or '<unset>'} "
        f"twoway={TWOWAY_STREAM} lan={LAN_HOST or '<unset>'}:{LAN_PORT}")
    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/health", health)
    app.router.add_get("/mic/{token}", mic_stream)
    app.router.add_static("/static", "/app/www")
    web.run_app(app, host="0.0.0.0", port=PORT, print=None)


if __name__ == "__main__":
    main()
