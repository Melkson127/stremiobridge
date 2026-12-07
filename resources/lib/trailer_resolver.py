# -*- coding: utf-8 -*-
"""Fast, non-blocking YouTube trailer resolver producing direct DASH MPD manifests for Kodi InputStream Adaptive."""

from html import escape
import http.server
import json
import os
import re
import ssl
import threading
import time
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_MPD_CACHE_TTL = 1200  # 20 minutes
_VISITOR_TTL = 7200  # 2 hours
_MAX_MPD_FILES = 25

_LOCK = threading.Lock()
_VISITOR_CACHE = {}
_MPD_CACHE = {}

_CLIENTS = [
    {
        "name": "IOS",
        "client_id": "5",
        "client_version": "20.10.4",
        "user_agent": "com.google.ios.youtube/20.10.4 (iPhone16,2; U; CPU iOS 18_3_2 like Mac OS X;)",
        "context": {
            "clientName": "IOS",
            "clientVersion": "20.10.4",
            "deviceMake": "Apple",
            "deviceModel": "iPhone16,2",
            "osName": "iPhone",
            "osVersion": "18.3.2.22D82",
            "hl": "pt",
            "gl": "BR",
        },
    },
    {
        "name": "ANDROID_VR",
        "client_id": "28",
        "client_version": "1.65.10",
        "user_agent": "com.google.android.apps.youtube.vr.oculus/1.65.10 (Linux; U; Android 14; eureka-user Build/UP1A.231005.007.A1) gzip",
        "context": {
            "androidSdkVersion": "34",
            "clientName": "ANDROID_VR",
            "clientVersion": "1.65.10",
            "deviceMake": "Oculus",
            "deviceModel": "Quest 3",
            "osName": "Android",
            "osVersion": "14",
            "hl": "pt",
            "gl": "BR",
        },
    },
]

_PREFERRED_VIDEO_ITAGS = (136, 135, 134)  # 720p, 480p, 360p H.264/avc1
_PREFERRED_AUDIO_ITAGS = (140, 139)  # AAC mp4a


def _build_ssl_context():
    candidates = []
    try:
        import xbmcvfs
        candidates.append(xbmcvfs.translatePath("special://xbmc/system/certs/cacert.pem"))
    except Exception:
        pass
    candidates.append(r"C:\Program Files\Kodi\system\certs\cacert.pem")
    for path in candidates:
        if path and os.path.isfile(path):
            return ssl.create_default_context(cafile=path)
    return ssl.create_default_context()


def extract_youtube_id(raw_url):
    """Extract an 11-character YouTube video ID from a Kodi plugin URL, YouTube URL, or bare ID."""
    text = (raw_url or "").strip()
    if not text:
        return ""
    if _YT_ID_RE.match(text):
        return text

    parsed = urlparse(text)
    qs = parse_qs(parsed.query)
    for key in ("video_id", "videoid", "v"):
        vals = qs.get(key)
        if vals and _YT_ID_RE.match(vals[0].strip()):
            return vals[0].strip()

    if "youtu.be" in (parsed.netloc or "").lower():
        seg = parsed.path.strip("/").split("/")[0]
        if _YT_ID_RE.match(seg):
            return seg

    match = re.search(r"(?:embed/|shorts/|video_id=)([A-Za-z0-9_-]{11})", text)
    return match.group(1) if match else ""


def _post_json(url, payload, headers, timeout=5):
    req = Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urlopen(req, timeout=timeout, context=_build_ssl_context()) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _get_visitor_data(client, timeout=5):
    now = time.time()
    cname = client["name"]
    with _LOCK:
        cached = _VISITOR_CACHE.get(cname)
        if cached and (now - cached[1] < _VISITOR_TTL):
            return cached[0]

    headers = {
        "Content-Type": "application/json",
        "Origin": "https://www.youtube.com",
        "User-Agent": client["user_agent"],
        "X-YouTube-Client-Name": client["client_id"],
        "X-YouTube-Client-Version": client["client_version"],
    }
    try:
        resp = _post_json(
            "https://www.youtube.com/youtubei/v1/visitor_id?prettyPrint=false",
            {"context": {"client": client["context"]}},
            headers,
            timeout=timeout,
        )
        vd = ((resp.get("responseContext") or {}).get("visitorData")) or ""
    except Exception:
        vd = ""

    if vd:
        with _LOCK:
            _VISITOR_CACHE[cname] = (vd, now)
    return vd


def _pick_video_format(adaptive_formats):
    by_itag = {}
    for fmt in adaptive_formats:
        itag = fmt.get("itag")
        if itag in _PREFERRED_VIDEO_ITAGS and fmt.get("url") and fmt.get("initRange") and fmt.get("indexRange"):
            by_itag.setdefault(itag, fmt)
    for itag in _PREFERRED_VIDEO_ITAGS:
        if itag in by_itag:
            return by_itag[itag]
    return None


def _pick_audio_format(adaptive_formats):
    cands = [
        fmt for fmt in adaptive_formats
        if fmt.get("itag") in _PREFERRED_AUDIO_ITAGS
        and fmt.get("url")
        and fmt.get("initRange")
        and fmt.get("indexRange")
    ]
    if not cands:
        return None

    def _score(fmt):
        track = fmt.get("audioTrack") or {}
        tid = str(track.get("id") or "").lower()
        is_default = bool(track.get("audioIsDefault"))
        is_auto_dub = bool(track.get("isAutoDubbed"))
        is_pt = tid.startswith("pt")
        itag_bonus = 1 if fmt.get("itag") == 140 else 0
        if is_pt and not is_auto_dub:
            return (5, itag_bonus)
        if is_default or not track:
            return (4, itag_bonus)
        if is_pt:
            return (3, itag_bonus)
        if not is_auto_dub:
            return (2, itag_bonus)
        return (1, itag_bonus)

    cands.sort(key=_score, reverse=True)
    return cands[0]


def _extract_mime_and_codecs(raw_mime, fallback_mime, fallback_codecs):
    mime = fallback_mime
    codecs = fallback_codecs
    if raw_mime:
        parts = [p.strip() for p in raw_mime.split(";")]
        if parts and parts[0]:
            mime = parts[0]
        m = re.search(r'codecs="([^"]+)"', raw_mime)
        if m:
            codecs = m.group(1)
    return mime, codecs


def build_dash_mpd(video_fmt, audio_fmt, duration_secs):
    """Build a minimal static DASH MPD XML pointing directly to Google CDN video/audio byte ranges."""
    dur = max(1, int(duration_secs or 120))
    v_mime, v_codecs = _extract_mime_and_codecs(video_fmt.get("mimeType"), "video/mp4", "avc1.4D401F")
    a_mime, a_codecs = _extract_mime_and_codecs(audio_fmt.get("mimeType"), "audio/mp4", "mp4a.40.2")

    v_init = video_fmt["initRange"]
    v_idx = video_fmt["indexRange"]
    a_init = audio_fmt["initRange"]
    a_idx = audio_fmt["indexRange"]

    v_url = escape(video_fmt["url"], quote=False)
    a_url = escape(audio_fmt["url"], quote=False)
    v_bw = int(video_fmt.get("bitrate") or video_fmt.get("averageBitrate") or 1500000)
    a_bw = int(audio_fmt.get("bitrate") or audio_fmt.get("averageBitrate") or 128000)
    v_w = int(video_fmt.get("width") or 1280)
    v_h = int(video_fmt.get("height") or 720)
    v_fps = int(video_fmt.get("fps") or 30)

    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" '
        'profiles="urn:mpeg:dash:profile:isoff-on-demand:2011" '
        f'type="static" mediaPresentationDuration="PT{dur}S" minBufferTime="PT1.5S">\n'
        f'  <Period duration="PT{dur}S">\n'
        f'    <AdaptationSet id="0" mimeType="{v_mime}" subsegmentAlignment="true">\n'
        f'      <Representation id="{video_fmt.get("itag", 136)}" codecs="{v_codecs}" '
        f'width="{v_w}" height="{v_h}" frameRate="{v_fps}" bandwidth="{v_bw}">\n'
        f'        <BaseURL>{v_url}</BaseURL>\n'
        f'        <SegmentBase indexRange="{v_idx["start"]}-{v_idx["end"]}">\n'
        f'          <Initialization range="{v_init["start"]}-{v_init["end"]}"/>\n'
        '        </SegmentBase>\n'
        '      </Representation>\n'
        '    </AdaptationSet>\n'
        f'    <AdaptationSet id="1" mimeType="{a_mime}" subsegmentAlignment="true">\n'
        f'      <Representation id="{audio_fmt.get("itag", 140)}" codecs="{a_codecs}" bandwidth="{a_bw}">\n'
        f'        <BaseURL>{a_url}</BaseURL>\n'
        f'        <SegmentBase indexRange="{a_idx["start"]}-{a_idx["end"]}">\n'
        f'          <Initialization range="{a_init["start"]}-{a_init["end"]}"/>\n'
        '        </SegmentBase>\n'
        '      </Representation>\n'
        '    </AdaptationSet>\n'
        '  </Period>\n'
        '</MPD>\n'
    )


def _prune_old_mpds(cache_dir):
    try:
        entries = [
            os.path.join(cache_dir, f)
            for f in os.listdir(cache_dir)
            if f.startswith("trailer_") and f.endswith(".mpd")
        ]
        if len(entries) <= _MAX_MPD_FILES:
            return
        entries.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        for old in entries[_MAX_MPD_FILES:]:
            try:
                os.remove(old)
            except OSError:
                pass
    except OSError:
        pass


def resolve_mpd_xml(video_id, timeout=5):
    """Resolve a YouTube video_id into an in-memory direct-CDN DASH MPD XML dict (cached 20 min)."""
    vid = extract_youtube_id(video_id)
    if not vid:
        return None

    now = time.time()
    with _LOCK:
        cached = _MPD_CACHE.get(vid)
        if cached and (now - cached["ts"] < _MPD_CACHE_TTL) and cached.get("mpd_xml"):
            return cached

    for client in _CLIENTS:
        vd = _get_visitor_data(client, timeout=timeout)
        headers = {
            "Content-Type": "application/json",
            "Origin": "https://www.youtube.com",
            "User-Agent": client["user_agent"],
            "X-YouTube-Client-Name": client["client_id"],
            "X-YouTube-Client-Version": client["client_version"],
        }
        if vd:
            headers["X-Goog-Visitor-Id"] = vd

        try:
            data = _post_json(
                "https://www.youtube.com/youtubei/v1/player?prettyPrint=false",
                {
                    "videoId": vid,
                    "context": {"client": client["context"]},
                    "contentCheckOk": True,
                    "racyCheckOk": True,
                },
                headers,
                timeout=timeout,
            )
        except Exception:
            continue

        status = (data.get("playabilityStatus") or {}).get("status")
        if status != "OK":
            continue

        afmts = (data.get("streamingData") or {}).get("adaptiveFormats") or []
        v_fmt = _pick_video_format(afmts)
        a_fmt = _pick_audio_format(afmts)
        if not v_fmt or not a_fmt:
            continue

        dur = int((data.get("videoDetails") or {}).get("lengthSeconds") or 120)
        mpd_xml = build_dash_mpd(v_fmt, a_fmt, dur)

        entry = {
            "video_id": vid,
            "mpd_xml": mpd_xml,
            "user_agent": client["user_agent"],
            "duration": dur,
            "ts": time.time(),
        }
        with _LOCK:
            _MPD_CACHE[vid] = entry
        return entry

    return None


class LocalMpdServer:
    """Tiny localhost HTTP server serving only 1-2 KB DASH MPD XMLs to InputStream Adaptive (zero media proxying)."""

    def __init__(self):
        self._store = {}
        self._lock = threading.Lock()
        self._server = None
        self._thread = None
        self.port = 0

    def start(self):
        if self._server is not None:
            return self.port
        parent = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                return

            def do_GET(self):  # noqa: N802
                path = self.path.split("?", 1)[0].strip("/")
                if path.startswith("mpd/") and path.endswith(".mpd"):
                    vid = path[4:-4]
                    with parent._lock:
                        xml_str = parent._store.get(vid)
                    if xml_str:
                        body = xml_str.encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/dash+xml")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                self.send_response(404)
                self.end_headers()

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self.port

    def register(self, video_id, mpd_xml):
        if self._server is None:
            self.start()
        with self._lock:
            self._store[video_id] = mpd_xml
            if len(self._store) > _MAX_MPD_FILES:
                oldest = next(iter(self._store))
                self._store.pop(oldest, None)
        return f"http://127.0.0.1:{self.port}/mpd/{video_id}.mpd"

    def stop(self):
        srv = self._server
        self._server = None
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass


def resolve_to_mpd(video_id, cache_dir, timeout=5):
    """Compatibility helper writing resolved DASH MPD XML to disk."""
    entry = resolve_mpd_xml(video_id, timeout=timeout)
    if not entry:
        return None
    os.makedirs(cache_dir, exist_ok=True)
    mpd_path = os.path.join(cache_dir, f"trailer_{entry['video_id']}.mpd")
    tmp_path = f"{mpd_path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        fh.write(entry["mpd_xml"])
    os.replace(tmp_path, mpd_path)
    _prune_old_mpds(cache_dir)
    result = dict(entry)
    result["mpd_path"] = mpd_path
    return result
