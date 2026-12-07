# -*- coding: utf-8 -*-
"""Intro / Recap / Credits segment detection using embedded chapters, IntroDB, and TheIntroDB v4."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import ssl
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

INTRODB_URL = "https://api.introdb.app/segments"
THEINTRODB_URL = "https://api.theintrodb.org/v4/media"

CACHE_FILENAME = "intro_cache.json"
CACHE_TTL_HIT = 30 * 86400   # 30 days
CACHE_TTL_MISS = 86400       # 24 hours
MAX_CACHE_ENTRIES = 300

USER_AGENT = "StremioBridge/1.9 (Kodi)"

_INTRO_CH_RE = re.compile(
    r"\b(?:intro(?:duction)?|opening(?:\s+credits|\s+theme)?|op\s*\d*|abertura|vinheta|main\s+titles?)\b",
    re.IGNORECASE,
)
_RECAP_CH_RE = re.compile(
    r"\b(?:recap|previously(?:\s+on)?|resumo|anteriormente)\b",
    re.IGNORECASE,
)
_OUTRO_CH_RE = re.compile(
    r"\b(?:outro|ending(?:\s+credits|\s+theme)?|ed\s*\d*|end\s+credits|credits|cr[eé]ditos|encerramento)\b",
    re.IGNORECASE,
)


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


def _http_get_json(url, timeout=4):
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}, method="GET")
    with urlopen(req, timeout=timeout, context=_build_ssl_context()) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw else {}


def _to_float(val, default=None):
    if val is None or val == "":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _extract_sec(entry, sec_key, ms_key):
    sec = _to_float(entry.get(sec_key))
    if sec is not None:
        return sec
    ms = _to_float(entry.get(ms_key))
    if ms is not None:
        return ms / 1000.0
    return None


def detect_chapter_segments(chapters, total_time=0.0):
    """Detect recap / intro / outro segments from embedded video chapters."""
    if not chapters:
        return []

    parsed = []
    for ch in chapters:
        if isinstance(ch, dict):
            name = str(ch.get("name") or ch.get("label") or "").strip()
            start = _to_float(ch.get("start"), 0.0)
            end = _to_float(ch.get("end"))
        elif isinstance(ch, (list, tuple)) and len(ch) >= 2:
            name = str(ch[0] or "").strip()
            start = _to_float(ch[1], 0.0)
            end = _to_float(ch[2]) if len(ch) >= 3 else None
        else:
            continue
        if name:
            parsed.append({"name": name, "start": max(0.0, start), "end": end})

    parsed.sort(key=lambda item: item["start"])
    out = []
    for idx, ch in enumerate(parsed):
        end = ch["end"]
        if end is None:
            if idx + 1 < len(parsed):
                end = parsed[idx + 1]["start"]
            elif total_time and total_time > ch["start"]:
                end = float(total_time)
        name = ch["name"]
        kind = None
        if _RECAP_CH_RE.search(name):
            kind = "recap"
        elif _INTRO_CH_RE.search(name):
            kind = "intro"
        elif _OUTRO_CH_RE.search(name):
            kind = "outro"
        if kind:
            out.append({
                "kind": kind,
                "start": ch["start"],
                "end": end,
                "confidence": 1.0,
                "source": "chapters",
            })
    return out


def parse_introdb_response(data):
    """Normalize IntroDB (/segments) JSON response into standard segment dicts."""
    if not isinstance(data, dict):
        return []
    out = []
    for key, kind in (("recap", "recap"), ("intro", "intro"), ("outro", "outro")):
        entry = data.get(key)
        if not isinstance(entry, dict):
            continue
        start = _extract_sec(entry, "start_sec", "start_ms")
        end = _extract_sec(entry, "end_sec", "end_ms")
        if start is None:
            continue
        conf = _to_float(entry.get("confidence"), 1.0)
        out.append({
            "kind": kind,
            "start": start,
            "end": end,
            "confidence": conf,
            "source": "introdb",
        })
    return out


def parse_theintrodb_response(data):
    """Normalize TheIntroDB v4 (/v4/media) JSON response into standard segment dicts."""
    if not isinstance(data, dict):
        return []
    out = []
    for key, kind in (("recap", "recap"), ("intro", "intro"), ("credits", "outro"), ("outro", "outro")):
        entries = data.get(key)
        if isinstance(entries, dict):
            entries = [entries]
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            start = _extract_sec(entry, "start_sec", "start_ms")
            end = _extract_sec(entry, "end_sec", "end_ms")
            if start is None:
                continue
            conf = _to_float(entry.get("confidence"), 0.85)
            out.append({
                "kind": kind,
                "start": start,
                "end": end,
                "confidence": conf,
                "source": "theintrodb",
            })
            break
    return out


def fetch_introdb(imdb_id, season, episode, timeout=4):
    """Query IntroDB public API for episode skip segments."""
    clean_imdb = (imdb_id or "").strip()
    if not clean_imdb.startswith("tt") or season is None or episode is None:
        return []
    qs = urlencode({"imdb_id": clean_imdb, "season": int(season), "episode": int(episode)})
    try:
        data = _http_get_json(f"{INTRODB_URL}?{qs}", timeout=timeout)
        return parse_introdb_response(data)
    except Exception:
        return []


def fetch_theintrodb(imdb_id, season, episode, duration_ms=0, timeout=4):
    """Query TheIntroDB v4 public API for episode skip segments."""
    clean_imdb = (imdb_id or "").strip()
    if not clean_imdb.startswith("tt") or season is None or episode is None:
        return []
    params = {"imdb_id": clean_imdb, "season": int(season), "episode": int(episode)}
    if duration_ms and int(duration_ms) > 0:
        params["duration_ms"] = int(duration_ms)
    try:
        data = _http_get_json(f"{THEINTRODB_URL}?{urlencode(params)}", timeout=timeout)
        return parse_theintrodb_response(data)
    except Exception:
        return []


def merge_and_validate_segments(source_lists, total_time=0.0, min_confidence=0.5):
    """Merge segments in priority order (chapters > IntroDB > TheIntroDB) and enforce safety bounds."""
    dur = float(total_time or 0.0)
    chosen_by_kind = {}

    for seg_list in source_lists or []:
        for seg in seg_list or []:
            kind = seg.get("kind")
            if kind not in ("recap", "intro", "outro") or kind in chosen_by_kind:
                continue
            start = _to_float(seg.get("start"))
            end = _to_float(seg.get("end"))
            conf = _to_float(seg.get("confidence"), 1.0)
            if start is None or start < 0.0:
                continue
            if conf < float(min_confidence or 0.0):
                continue

            if kind == "outro":
                if end is None:
                    end = dur if (dur > start + 3.0) else (start + 120.0)
                if end - start < 3.0:
                    continue
                if dur >= 300.0 and start < dur * 0.55:
                    continue
                if dur <= 0.0 and start < 60.0:
                    continue
            else:
                if end is None:
                    continue
                span = end - start
                if span < 4.0 or span > 240.0:
                    continue
                if dur > 0.0 and end >= dur - 5.0:
                    continue

            chosen_by_kind[kind] = {
                "kind": kind,
                "start": round(start, 2),
                "end": round(end, 2),
                "confidence": round(conf, 3),
                "source": str(seg.get("source") or "unknown"),
            }

    return sorted(chosen_by_kind.values(), key=lambda item: item["start"])


def _cache_path(data_dir):
    return os.path.join(data_dir, CACHE_FILENAME) if data_dir else ""


def _read_cache(data_dir):
    path = _cache_path(data_dir)
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            data = json.load(fh)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_cache(data_dir, cache):
    path = _cache_path(data_dir)
    if not path:
        return
    try:
        os.makedirs(data_dir, exist_ok=True)
        if len(cache) > MAX_CACHE_ENTRIES:
            ordered = sorted(cache.items(), key=lambda kv: float((kv[1] or {}).get("ts") or 0), reverse=True)
            cache = dict(ordered[:MAX_CACHE_ENTRIES])
        tmp = f"{path}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(cache, fh, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass


def get_cached_segments(data_dir, cache_key):
    """Return cached online segments list, or None on cache miss/expiration."""
    cache = _read_cache(data_dir)
    entry = cache.get(cache_key)
    if not isinstance(entry, dict):
        return None
    segs = entry.get("segments")
    if not isinstance(segs, list):
        return None
    ttl = CACHE_TTL_HIT if segs else CACHE_TTL_MISS
    if time.time() - float(entry.get("ts") or 0) > ttl:
        return None
    return segs


def save_cached_segments(data_dir, cache_key, segments):
    cache = _read_cache(data_dir)
    cache[cache_key] = {"ts": time.time(), "segments": list(segments or [])}
    _write_cache(data_dir, cache)


def get_segments(
    data_dir,
    imdb_id,
    season,
    episode,
    total_time=0.0,
    chapters=None,
    min_confidence=0.5,
    timeout=4,
):
    """Resolve and validate skip segments from embedded chapters + cached/live IntroDB & TheIntroDB v4."""
    ch_segs = detect_chapter_segments(chapters, total_time=total_time) if chapters else []

    clean_imdb = (imdb_id or "").strip()
    online_segs = []
    if clean_imdb.startswith("tt") and season is not None and episode is not None:
        cache_key = f"{clean_imdb}:{int(season)}:{int(episode)}"
        cached = get_cached_segments(data_dir, cache_key) if data_dir else None
        if cached is not None:
            online_segs = cached
        else:
            dur_ms = int(float(total_time or 0.0) * 1000)
            with ThreadPoolExecutor(max_workers=2) as pool:
                f_idb = pool.submit(fetch_introdb, clean_imdb, season, episode, timeout)
                f_tidb = pool.submit(fetch_theintrodb, clean_imdb, season, episode, dur_ms, timeout)
                idb_segs = f_idb.result() or []
                tidb_segs = f_tidb.result() or []
            online_segs = merge_and_validate_segments(
                [idb_segs, tidb_segs],
                total_time=total_time,
                min_confidence=min_confidence,
            )
            if data_dir:
                save_cached_segments(data_dir, cache_key, online_segs)

    return merge_and_validate_segments(
        [ch_segs, online_segs],
        total_time=total_time,
        min_confidence=min_confidence,
    )
