# -*- coding: utf-8 -*-
"""Lightweight HTTP+JSON client for the Stremio add-on protocol."""

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import re
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, quote, urlencode
from urllib.request import Request, urlopen

STREMIO_API_BASE = "https://api.strem.io/api"
STREMIO_LINK_API_BASE = "https://link.stremio.com/api/v2"
CINEMETA_BASE = "https://v3-cinemeta.strem.io"
DEFAULT_USER_AGENT = "StremioBridge/1.4 (Kodi)"

_GENRE_PT_MAP = {
    "Action": "Ação",
    "Adventure": "Aventura",
    "Animation": "Animação",
    "Biography": "Biografia",
    "Comedy": "Comédia",
    "Crime": "Crime",
    "Documentary": "Documentário",
    "Drama": "Drama",
    "Family": "Família",
    "Fantasy": "Fantasia",
    "History": "História",
    "Horror": "Terror",
    "Music": "Música",
    "Musical": "Musical",
    "Mystery": "Mistério",
    "Romance": "Romance",
    "Sci-Fi": "Ficção Científica",
    "Science Fiction": "Ficção Científica",
    "Sport": "Esporte",
    "Thriller": "Suspense",
    "War": "Guerra",
    "Western": "Faroeste",
}

_NON_BMP_RE = re.compile(r"[\U00010000-\U0010ffff\u200d\ufe0f]+")
_QUALITY_PATTERNS = [
    (4, "4k", "4K", "FFFFD54F", re.compile(r"\b(4k|2160p|uhd)\b", re.IGNORECASE)),
    (3, "1080p", "1080p", "FF4FC3F7", re.compile(r"\b(1080p|fhd|full\s*hd)\b", re.IGNORECASE)),
    (2, "720p", "720p", "FF81C784", re.compile(r"\b(720p|hd)\b", re.IGNORECASE)),
    (1, "sd", "SD", "FFB0BEC5", re.compile(r"\b(480p|360p|sd|cam|ts)\b", re.IGNORECASE)),
]
_AUDIO_PATTERNS = [
    ("dual", "Dual Áudio", "FFA5D6A7", re.compile(r"\b(dual|multi)\b", re.IGNORECASE)),
    ("dublado", "Dublado", "FF80CBC4", re.compile(r"\b(dublado|dub|pt[\s\-]?br|portugu[eê]s|nacional)\b", re.IGNORECASE)),
    ("legendado", "Legendado", "FFFFCC80", re.compile(r"\b(legendado|leg|sub)\b", re.IGNORECASE)),
    ("original", "Original", "FFCE93D8", re.compile(r"\b(original|ingl[eê]s|english|eng)\b", re.IGNORECASE)),
]


def _build_ssl_context():
    """Prefer Kodi's bundled CA bundle when available so HTTPS streams validate cleanly."""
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


def _http_json(url, method="GET", payload=None, timeout=10):
    """Fetch JSON from an HTTP/HTTPS URL using stdlib urllib."""
    headers = {
        "User-Agent": DEFAULT_USER_AGENT,
        "Accept": "application/json",
    }
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = Request(url, data=data, headers=headers, method=method)
    with urlopen(req, timeout=timeout, context=_build_ssl_context()) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return json.loads(raw)


def probe_stream_url(kodi_url, timeout=8):
    """Follow redirects and validate that a stream URL serves media (not HTML/4xx/5xx).

    Returns a dict: {ok, final_url, content_type, status, error}.
    """
    raw = (kodi_url or "").strip()
    if not raw:
        return {"ok": False, "final_url": "", "content_type": "", "status": 0, "error": "URL vazia"}

    if "|" in raw:
        base_url, header_qs = raw.split("|", 1)
        extra_headers = dict(parse_qsl(header_qs, keep_blank_values=True))
    else:
        base_url, header_qs = raw, ""
        extra_headers = {}

    headers = {
        "User-Agent": extra_headers.get("User-Agent") or "Kodi/21.3",
        "Accept": "*/*",
        "Connection": "close",
        "Range": "bytes=0-1023",
    }
    for k, v in extra_headers.items():
        if k.lower() != "range":
            headers[k] = v

    req = Request(base_url, headers=headers, method="GET")
    try:
        with urlopen(req, timeout=timeout, context=_build_ssl_context()) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            final_base = resp.geturl() or base_url
            raw_ct = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            sample = resp.read(256)
    except HTTPError as exc:
        return {
            "ok": False,
            "final_url": raw,
            "content_type": "",
            "status": int(exc.code),
            "error": f"HTTP {exc.code}",
        }
    except URLError as exc:
        return {
            "ok": False,
            "final_url": raw,
            "content_type": "",
            "status": 0,
            "error": str(exc.reason or exc),
        }
    except Exception as exc:
        return {
            "ok": False,
            "final_url": raw,
            "content_type": "",
            "status": 0,
            "error": str(exc),
        }

    if status >= 400:
        return {
            "ok": False,
            "final_url": raw,
            "content_type": raw_ct,
            "status": status,
            "error": f"HTTP {status}",
        }

    # Reject HTML/error pages disguised as 200 OK (common on dead proxy servers)
    if raw_ct in ("text/html", "application/json", "text/xml", "application/xml") or (
        raw_ct.startswith("text/") and raw_ct not in ("text/plain",)
    ):
        return {
            "ok": False,
            "final_url": raw,
            "content_type": raw_ct,
            "status": status,
            "error": f"Resposta inválida ({raw_ct})",
        }

    if sample and sample.lstrip().lower().startswith((b"<!doctype html", b"<html")):
        return {
            "ok": False,
            "final_url": raw,
            "content_type": raw_ct or "text/html",
            "status": status,
            "error": "Servidor retornou página HTML",
        }

    final_kodi_url = f"{final_base}|{header_qs}" if header_qs else final_base
    return {
        "ok": True,
        "final_url": final_kodi_url,
        "content_type": raw_ct,
        "status": status,
        "error": "",
    }


def clean_display_text(text):
    """Remove emojis/symbols that Kodi fonts cannot render and normalize spacing."""
    cleaned = _NON_BMP_RE.sub("", str(text or ""))
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    return cleaned.strip()


def normalize_base_url(manifest_or_base_url):
    """Return the Stremio add-on base URL (without trailing /manifest.json)."""
    url = (manifest_or_base_url or "").strip()
    if not url:
        return ""
    if url.startswith("stremio://"):
        url = "https://" + url[len("stremio://"):]
    if url.endswith("/manifest.json"):
        url = url[:-len("/manifest.json")]
    return url.rstrip("/")


def manifest_url_for(url):
    """Return the canonical /manifest.json URL for a Stremio add-on."""
    base = normalize_base_url(url)
    return f"{base}/manifest.json" if base else ""


def build_video_id(media_type, item_id, season=None, episode=None):
    """Build a Stremio video ID (e.g. tt1234567 or tt1234567:1:2)."""
    clean_id = (item_id or "").strip()
    if media_type == "series" and season is not None and episode is not None:
        if ":" not in clean_id:
            return f"{clean_id}:{int(season)}:{int(episode)}"
    return clean_id


def fetch_manifest(url, timeout=10):
    """Download and return an add-on's manifest dictionary."""
    m_url = manifest_url_for(url)
    if not m_url:
        raise ValueError("Empty manifest URL")
    manifest = _http_json(m_url, timeout=timeout)
    manifest["_base_url"] = normalize_base_url(m_url)
    return manifest


def get_catalog(base_url, media_type, catalog_id, skip=0, search=None, timeout=10):
    """Fetch items from a Stremio catalog endpoint."""
    base = normalize_base_url(base_url)
    extra_parts = []
    if search:
        extra_parts.append(f"search={quote(search, safe='')}")
    if skip and int(skip) > 0:
        extra_parts.append(f"skip={int(skip)}")
    if extra_parts:
        extra = "&".join(extra_parts)
        url = f"{base}/catalog/{quote(media_type)}/{quote(catalog_id)}/{extra}.json"
    else:
        url = f"{base}/catalog/{quote(media_type)}/{quote(catalog_id)}.json"
    data = _http_json(url, timeout=timeout)
    return data.get("metas", [])


def get_meta(base_url, media_type, item_id, timeout=10):
    """Fetch detailed metadata for a movie or series."""
    base = normalize_base_url(base_url)
    url = f"{base}/meta/{quote(media_type)}/{quote(item_id, safe=':')}.json"
    data = _http_json(url, timeout=timeout)
    return data.get("meta", {})


def get_series_meta_enriched(base_url, series_id, timeout=10):
    """Fetch series metadata from addon and enrich missing artwork/episodes/synopses from Cinemeta."""
    meta = {}
    if base_url:
        try:
            meta = get_meta(base_url, "series", series_id, timeout=timeout) or {}
        except Exception:
            meta = {}

    clean_id = str(series_id or "").strip()
    need_cm = clean_id.startswith("tt") and (
        not meta.get("videos")
        or not meta.get("background")
        or not meta.get("logo")
        or not meta.get("description")
    )
    if need_cm:
        try:
            cm_meta = get_meta(CINEMETA_BASE, "series", clean_id, timeout=min(6, timeout)) or {}
        except Exception:
            cm_meta = {}
        if cm_meta:
            merged = dict(cm_meta)
            for key, val in meta.items():
                if val:
                    merged[key] = val
            # Merge episode thumbnails/overviews if addon returned sparse videos
            if meta.get("videos") and cm_meta.get("videos"):
                cm_by_se = {}
                for ep in cm_meta["videos"]:
                    s = ep.get("season")
                    e = ep.get("episode") if ep.get("episode") is not None else ep.get("number")
                    if s is not None and e is not None:
                        cm_by_se[(int(s), int(e))] = ep
                enriched_vids = []
                for ep in meta["videos"]:
                    ep_copy = dict(ep)
                    s = ep_copy.get("season")
                    e = ep_copy.get("episode") if ep_copy.get("episode") is not None else ep_copy.get("number")
                    if s is not None and e is not None:
                        cm_ep = cm_by_se.get((int(s), int(e))) or {}
                        for fld in ("thumbnail", "overview", "description", "released", "firstAired", "title", "name"):
                            if not ep_copy.get(fld) and cm_ep.get(fld):
                                ep_copy[fld] = cm_ep[fld]
                    enriched_vids.append(ep_copy)
                merged["videos"] = enriched_vids
            meta = merged
    return meta


def group_series_seasons(meta):
    """Group a series meta's videos list into ordered (season_num, episodes) tuples (Specials/0 last)."""
    buckets = {}
    for ep in (meta or {}).get("videos") or []:
        if not isinstance(ep, dict):
            continue
        raw_s = ep.get("season")
        raw_e = ep.get("episode") if ep.get("episode") is not None else ep.get("number")
        try:
            s_num = int(raw_s) if raw_s is not None else 1
        except (TypeError, ValueError):
            s_num = 1
        try:
            e_num = int(raw_e) if raw_e is not None else 1
        except (TypeError, ValueError):
            e_num = 1
        item = dict(ep)
        item["_season"] = s_num
        item["_episode"] = e_num
        buckets.setdefault(s_num, []).append(item)

    ordered = []
    for s_num in sorted(buckets.keys(), key=lambda s: (1 if s == 0 else 0, s)):
        eps = sorted(buckets[s_num], key=lambda x: x["_episode"])
        ordered.append((s_num, eps))
    return ordered


def find_next_episode(series_id, current_season, current_episode, base_url="", timeout=6):
    """Find the next regular episode after (current_season, current_episode), or None."""
    try:
        cur_s = int(current_season)
        cur_e = int(current_episode)
    except (TypeError, ValueError):
        return None

    meta = get_series_meta_enriched(base_url, series_id, timeout=timeout)
    if not meta:
        return None
    seasons = [(s, eps) for s, eps in group_series_seasons(meta) if s > 0]
    flat = []
    for s_num, eps in seasons:
        for ep in eps:
            flat.append((s_num, ep["_episode"], ep))

    next_ep = None
    for idx, (s_num, e_num, _) in enumerate(flat):
        if s_num == cur_s and e_num == cur_e:
            if idx + 1 < len(flat):
                next_ep = flat[idx + 1]
            break
        if (s_num, e_num) > (cur_s, cur_e):
            next_ep = (s_num, e_num, flat[idx][2])
            break

    if not next_ep:
        return None

    ns, ne, ep = next_ep
    show_title = clean_display_text(meta.get("name") or "")
    ep_title = clean_display_text(ep.get("title") or ep.get("name") or f"S{ns:02d}E{ne:02d}")
    ep_plot = clean_display_text(ep.get("overview") or ep.get("description") or "")
    thumb = (ep.get("thumbnail") or "").strip()
    poster = (meta.get("poster") or "").strip()
    bg = (meta.get("background") or "").strip()
    logo = (meta.get("logo") or "").strip()
    return {
        "imdb": str(series_id).strip(),
        "show_title": show_title,
        "season": ns,
        "episode": ne,
        "title": ep_title,
        "plot": ep_plot,
        "thumb": thumb or bg or poster,
        "poster": poster or thumb,
        "fanart": thumb or bg,
        "clearlogo": logo,
        "year": str(meta.get("releaseInfo") or meta.get("year") or ""),
        "base_url": base_url or "",
    }


def extract_youtube_trailer_url(meta):
    """Extract a Kodi plugin.video.youtube trailer URL from a Stremio/Cinemeta meta dict."""
    if not isinstance(meta, dict):
        return ""
    existing = (meta.get("trailer") or "").strip()
    if existing.startswith("plugin://"):
        return existing

    yt_id = ""
    for entry in meta.get("trailers") or []:
        if isinstance(entry, dict) and entry.get("source"):
            yt_id = str(entry["source"]).strip()
            break
    if not yt_id:
        for entry in meta.get("trailerStreams") or []:
            if isinstance(entry, dict) and entry.get("ytId"):
                yt_id = str(entry["ytId"]).strip()
                break
    if not yt_id:
        return ""
    return f"plugin://plugin.video.youtube/play/?video_id={quote(yt_id, safe='')}"


def parse_runtime_seconds(raw_runtime):
    """Parse runtime strings like '169 min' or '2h 15m' into seconds."""
    text = str(raw_runtime or "").strip().lower()
    if not text:
        return 0
    hm = re.search(r"(\d+)\s*h\s*(\d+)?", text)
    if hm:
        hours = int(hm.group(1))
        mins = int(hm.group(2) or 0)
        return (hours * 60 + mins) * 60
    mm = re.search(r"(\d+)", text)
    if mm:
        val = int(mm.group(1))
        return val * 60 if val < 600 else val
    return 0


def translate_genres(genres):
    """Translate common English Cinemeta genres to PT-BR for Nimbus Hero display."""
    out = []
    for g in genres or []:
        clean = clean_display_text(g)
        if clean:
            out.append(_GENRE_PT_MAP.get(clean, clean))
    return out


def fetch_cinemeta_enrichment(media_type, imdb_id, timeout=5):
    """Fetch Hero fanart, clearlogo, YouTube trailer, year, rating, and genres from Cinemeta."""
    clean_id = (imdb_id or "").strip()
    if not clean_id.startswith("tt"):
        return {}
    cm_type = "series" if media_type in ("series", "tv", "tvshow") else "movie"
    try:
        meta = get_meta(CINEMETA_BASE, cm_type, clean_id, timeout=timeout)
    except Exception:
        return {}
    if not isinstance(meta, dict) or not meta:
        return {}
    return {
        "background": (meta.get("background") or "").strip(),
        "logo": (meta.get("logo") or "").strip(),
        "trailer": extract_youtube_trailer_url(meta),
        "releaseInfo": str(meta.get("releaseInfo") or meta.get("year") or "").strip(),
        "imdbRating": str(meta.get("imdbRating") or "").strip(),
        "genres": translate_genres(meta.get("genres") or []),
        "runtime": str(meta.get("runtime") or "").strip(),
        "poster": (meta.get("poster") or "").strip(),
    }


def enrich_catalog_metas(metas, media_type, cache_get=None, cache_save=None, timeout=5, max_workers=10):
    """Enrich catalog items missing Hero background/clearlogo/trailer via Cinemeta in parallel."""
    if not metas:
        return []

    enriched = [dict(m) for m in metas]
    to_fetch = []

    for idx, meta in enumerate(enriched):
        item_id = str(meta.get("id") or "").strip()
        if not item_id.startswith("tt"):
            continue
        has_bg = bool((meta.get("background") or "").strip())
        has_logo = bool((meta.get("logo") or "").strip())
        has_trailer = bool(extract_youtube_trailer_url(meta))
        if has_bg and has_logo and has_trailer:
            if not meta.get("trailer"):
                meta["trailer"] = extract_youtube_trailer_url(meta)
            continue

        cached = cache_get(item_id) if cache_get else None
        if cached:
            _merge_enrichment(meta, cached)
        else:
            to_fetch.append((idx, item_id))

    if to_fetch:
        fetched_map = {}
        with ThreadPoolExecutor(max_workers=min(max_workers, len(to_fetch))) as pool:
            futures = {
                pool.submit(fetch_cinemeta_enrichment, media_type, item_id, timeout): (idx, item_id)
                for idx, item_id in to_fetch
            }
            for fut in as_completed(futures):
                idx, item_id = futures[fut]
                try:
                    info = fut.result() or {}
                except Exception:
                    info = {}
                if info:
                    _merge_enrichment(enriched[idx], info)
                    fetched_map[item_id] = info
        if cache_save and fetched_map:
            try:
                cache_save(fetched_map)
            except Exception:
                pass

    return enriched


def _merge_enrichment(meta, info):
    """Fill missing artwork, trailer, and metadata fields without overwriting addon PT-BR text."""
    if not meta.get("background") and info.get("background"):
        meta["background"] = info["background"]
    if not meta.get("logo") and info.get("logo"):
        meta["logo"] = info["logo"]
    if not meta.get("trailer") and info.get("trailer"):
        meta["trailer"] = info["trailer"]
    if not meta.get("poster") and info.get("poster"):
        meta["poster"] = info["poster"]
    if not meta.get("releaseInfo") and not meta.get("year") and info.get("releaseInfo"):
        meta["releaseInfo"] = info["releaseInfo"]
    if not meta.get("imdbRating") and info.get("imdbRating"):
        meta["imdbRating"] = info["imdbRating"]
    if not meta.get("genres") and info.get("genres"):
        meta["genres"] = info["genres"]
    if not meta.get("runtime") and info.get("runtime"):
        meta["runtime"] = info["runtime"]


def get_streams(base_url, media_type, video_id, timeout=10):
    """Fetch playable streams for a movie or episode from one add-on."""
    base = normalize_base_url(base_url)
    url = f"{base}/stream/{quote(media_type)}/{quote(video_id, safe=':')}.json"
    data = _http_json(url, timeout=timeout)
    return data.get("streams", [])


def get_subtitles(base_url, media_type, video_id, timeout=10):
    """Fetch subtitle tracks for a movie or episode from one add-on."""
    base = normalize_base_url(base_url)
    url = f"{base}/subtitles/{quote(media_type)}/{quote(video_id, safe=':')}.json"
    data = _http_json(url, timeout=timeout)
    return data.get("subtitles", [])


def format_kodi_stream_url(stream):
    """Convert a Stremio stream object into a Kodi-playable URL (with HTTP headers if present)."""
    url = (stream.get("url") or "").strip()
    if not url or not url.startswith(("http://", "https://")):
        return ""
    hints = stream.get("behaviorHints") or {}
    req_headers = (hints.get("proxyHeaders") or {}).get("request") or {}
    if not req_headers:
        return url
    encoded = urlencode({str(k): str(v) for k, v in req_headers.items()})
    separator = "&" if "|" in url else "|"
    return f"{url}{separator}{encoded}"


def format_stream_label(stream, addon_name=""):
    """Build a human-readable label for Kodi's stream selection dialog."""
    name = clean_display_text(stream.get("name") or addon_name or "Stream")
    raw_title = stream.get("title") or stream.get("description") or ""
    lines = [clean_display_text(part) for part in str(raw_title).splitlines() if clean_display_text(part)]
    title = " | ".join(lines)
    if title and title != name:
        return f"[{name}] {title}"
    return name


def detect_stream_traits(stream, addon_name=""):
    """Extract normalized (quality_key, quality_rank, audio_key) from a Stremio stream object."""
    raw_name = clean_display_text(stream.get("name") or addon_name or "Stream")
    raw_title = stream.get("title") or stream.get("description") or ""
    title_lines = [clean_display_text(p) for p in str(raw_title).splitlines() if clean_display_text(p)]
    combined = " ".join([raw_name] + title_lines)

    quality_key = ""
    quality_rank = 0
    for rank, qkey, _, _, rx in _QUALITY_PATTERNS:
        if rx.search(combined):
            quality_key = qkey
            quality_rank = rank
            break

    audio_key = ""
    for akey, _, _, rx in _AUDIO_PATTERNS:
        if rx.search(combined):
            audio_key = akey
            break

    return quality_key, quality_rank, audio_key


def format_stream_display(stream, addon_name=""):
    """Build rich two-line Kodi dialog labels (label, label2, quality_rank) for a stream."""
    raw_name = clean_display_text(stream.get("name") or addon_name or "Stream")
    raw_title = stream.get("title") or stream.get("description") or ""
    title_lines = [clean_display_text(p) for p in str(raw_title).splitlines() if clean_display_text(p)]
    combined = " ".join([raw_name] + title_lines)

    quality_rank = 0
    quality_badge = ""
    for rank, _, tag, color, rx in _QUALITY_PATTERNS:
        if rx.search(combined):
            quality_rank = rank
            quality_badge = f"[B][COLOR {color}]{tag}[/COLOR][/B]"
            break

    audio_badge = ""
    for _, tag, color, rx in _AUDIO_PATTERNS:
        if rx.search(combined):
            audio_badge = f"[COLOR {color}]{tag}[/COLOR]"
            break

    # Extract server/source name (often the last line in multi-line Stremio stream titles)
    source_hint = ""
    if len(title_lines) >= 2:
        source_hint = title_lines[-1]
    elif title_lines and title_lines[0] != raw_name:
        source_hint = title_lines[0]

    primary_parts = []
    if quality_badge:
        primary_parts.append(quality_badge)
    if audio_badge:
        primary_parts.append(audio_badge)
    if source_hint and source_hint.lower() not in (addon_name or "").lower():
        primary_parts.append(f"[B]{source_hint}[/B]")
    elif not primary_parts:
        primary_parts.append(f"[B]{raw_name}[/B]")

    display_label = "  •  ".join(primary_parts)

    secondary_parts = []
    if addon_name:
        secondary_parts.append(clean_display_text(addon_name))
    elif raw_name:
        secondary_parts.append(raw_name)

    extra_lines = [line for line in title_lines if line != source_hint]
    for line in extra_lines[:2]:
        if line and line not in secondary_parts:
            secondary_parts.append(line)

    hints = stream.get("behaviorHints") or {}
    if (hints.get("proxyHeaders") or {}).get("request"):
        secondary_parts.append("Headers")

    display_label2 = "  •  ".join(secondary_parts) if secondary_parts else raw_name
    return display_label, display_label2, quality_rank


def _supports_resource(manifest, resource_name, media_type, video_id):
    """Check whether a Stremio manifest declares support for a resource/type/id."""
    resources = manifest.get("resources") or []
    id_prefixes = manifest.get("idPrefixes")
    matched_resource = False
    for res in resources:
        if isinstance(res, str):
            if res == resource_name:
                matched_resource = True
        elif isinstance(res, dict) and res.get("name") == resource_name:
            types = res.get("types") or manifest.get("types") or []
            res_prefixes = res.get("idPrefixes", id_prefixes)
            if not types or media_type in types:
                if not res_prefixes or any(video_id.startswith(p) for p in res_prefixes):
                    return True
                return False
    if not matched_resource:
        return False
    types = manifest.get("types") or []
    if types and media_type not in types:
        return False
    if id_prefixes and not any(video_id.startswith(p) for p in id_prefixes):
        return False
    return True


def gather_streams(addons, media_type, video_id, timeout=10):
    """Query multiple Stremio add-ons in parallel and return HTTP-playable stream entries."""
    candidates = [
        a for a in addons
        if _supports_resource(a.get("manifest", {}), "stream", media_type, video_id)
    ]
    results = []
    if not candidates:
        return results

    with ThreadPoolExecutor(max_workers=min(6, len(candidates))) as pool:
        futures = {
            pool.submit(get_streams, a["base_url"], media_type, video_id, timeout): a
            for a in candidates
        }
        for fut in as_completed(futures):
            addon = futures[fut]
            manifest = addon.get("manifest", {})
            addon_name = manifest.get("name") or addon["base_url"]
            addon_logo = (manifest.get("logo") or "").strip()
            try:
                streams = fut.result() or []
            except Exception:
                continue
            for st in streams:
                kodi_url = format_kodi_stream_url(st)
                if not kodi_url:
                    continue
                display_label, display_label2, quality_rank = format_stream_display(st, addon_name)
                quality_key, _, audio_key = detect_stream_traits(st, addon_name)
                results.append({
                    "addon": addon_name,
                    "logo": addon_logo,
                    "label": format_stream_label(st, addon_name),
                    "display_label": display_label,
                    "display_label2": display_label2,
                    "quality_rank": quality_rank,
                    "quality_key": quality_key,
                    "audio_key": audio_key,
                    "url": kodi_url,
                    "raw": st,
                })

    results.sort(key=lambda item: item["quality_rank"], reverse=True)
    return results


def filter_preferred_streams(streams, preferred_addon="", preferred_quality="any", preferred_language="any"):
    """Filter gathered streams by preferred addon, quality, and audio language while preserving rank order."""
    pref_addon = clean_display_text(preferred_addon or "").lower()
    if pref_addon in ("", "any", "qualquer"):
        pref_addon = ""

    pref_quality = (preferred_quality or "any").strip().lower()
    if pref_quality in ("", "any", "qualquer"):
        pref_quality = ""

    pref_lang = (preferred_language or "any").strip().lower()
    if pref_lang in ("", "any", "qualquer"):
        pref_lang = ""

    matched = []
    for st in streams or []:
        addon_clean = clean_display_text(st.get("addon") or "").lower()
        if pref_addon and pref_addon not in addon_clean:
            continue

        qkey = (st.get("quality_key") or "").strip().lower()
        akey = (st.get("audio_key") or "").strip().lower()
        if not qkey or not akey:
            det_q, _, det_a = detect_stream_traits(st.get("raw") or {"name": st.get("label", "")}, st.get("addon", ""))
            qkey = qkey or det_q
            akey = akey or det_a

        if pref_quality and qkey != pref_quality:
            continue

        if pref_lang:
            if pref_lang == "dublado":
                if akey not in ("dublado", "dual"):
                    continue
            elif pref_lang == "dual":
                if akey != "dual":
                    continue
            elif pref_lang == "legendado":
                if akey != "legendado":
                    continue
            elif pref_lang == "original":
                if akey not in ("original", "dual"):
                    continue
            elif akey != pref_lang:
                continue

        matched.append(st)

    return matched


def gather_subtitles(addons, media_type, video_id, timeout=10):
    """Query subtitle add-ons in parallel and return subtitle URLs."""
    candidates = [
        a for a in addons
        if _supports_resource(a.get("manifest", {}), "subtitles", media_type, video_id)
    ]
    subs = []
    if not candidates:
        return subs

    with ThreadPoolExecutor(max_workers=min(4, len(candidates))) as pool:
        futures = {
            pool.submit(get_subtitles, a["base_url"], media_type, video_id, timeout): a
            for a in candidates
        }
        for fut in as_completed(futures):
            try:
                items = fut.result() or []
            except Exception:
                continue
            for item in items:
                sub_url = (item.get("url") or "").strip()
                if sub_url.startswith(("http://", "https://")):
                    subs.append({
                        "url": sub_url,
                        "lang": item.get("lang") or "und",
                    })
    return subs


def stremio_login(email, password, timeout=15):
    """Authenticate with email/password against api.strem.io and return (auth_key, user)."""
    login_resp = _http_json(
        f"{STREMIO_API_BASE}/login",
        method="POST",
        payload={"email": email, "password": password, "type": "Login"},
        timeout=timeout,
    )
    result = login_resp.get("result") or {}
    auth_key = result.get("authKey")
    if not auth_key:
        err = (login_resp.get("error") or {}).get("message") or "Falha no login Stremio"
        raise RuntimeError(err)
    return auth_key, (result.get("user") or {})


def stremio_create_link_code(timeout=15):
    """Request a Stremio TV/device pairing code and QR code URL from link.stremio.com."""
    resp = _http_json(
        f"{STREMIO_LINK_API_BASE}/create?type=Create",
        method="GET",
        timeout=timeout,
    )
    result = resp.get("result") or {}
    code = (result.get("code") or "").strip()
    link = (result.get("link") or "").strip()
    if not code or not link:
        err = (resp.get("error") or {}).get("message") or "Falha ao gerar código de pareamento"
        raise RuntimeError(err)
    return {
        "code": code,
        "link": link,
        "qrcode": (result.get("qrcode") or "").strip(),
    }


def stremio_read_link_code(code, timeout=10):
    """Poll link.stremio.com for pairing completion; returns None while pending, else {authKey, user}."""
    clean_code = quote((code or "").strip())
    if not clean_code:
        raise ValueError("Código de pareamento vazio")
    url = f"{STREMIO_LINK_API_BASE}/read?type=Read&code={clean_code}"
    try:
        resp = _http_json(url, method="GET", timeout=timeout)
    except HTTPError as exc:
        try:
            body = exc.read().decode("utf-8", errors="replace")
            resp = json.loads(body)
        except Exception:
            raise exc
    err = resp.get("error") or {}
    if err:
        if err.get("code") == 101:
            return None
        raise RuntimeError(err.get("message") or "Falha ao verificar código de pareamento")
    result = resp.get("result") or {}
    auth_key = (result.get("authKey") or "").strip()
    if not auth_key:
        return None
    return {
        "authKey": auth_key,
        "user": result.get("user") or {},
    }


def stremio_get_user(auth_key, timeout=15):
    """Return user profile metadata for an active Stremio authKey."""
    resp = _http_json(
        f"{STREMIO_API_BASE}/getUser",
        method="POST",
        payload={"type": "GetUser", "authKey": auth_key},
        timeout=timeout,
    )
    err = resp.get("error") or {}
    if err:
        raise RuntimeError(err.get("message") or "Sessão Stremio inválida ou expirada")
    return resp.get("result") or {}


def stremio_get_addons(auth_key, timeout=15):
    """Fetch HTTP/HTTPS add-on transportUrls from api.strem.io using an authKey."""
    clean_key = (auth_key or "").strip()
    if not clean_key:
        raise ValueError("authKey vazia")
    col_resp = _http_json(
        f"{STREMIO_API_BASE}/addonCollectionGet",
        method="POST",
        payload={"type": "AddonCollectionGet", "authKey": clean_key, "update": True},
        timeout=timeout,
    )
    err = col_resp.get("error") or {}
    if err:
        raise RuntimeError(err.get("message") or "Falha ao obter addons da conta Stremio")
    addons = (col_resp.get("result") or {}).get("addons") or []
    urls = []
    for entry in addons:
        t_url = entry.get("transportUrl")
        if t_url and t_url.startswith(("http://", "https://")):
            urls.append(t_url)
    return urls


def stremio_login_and_sync(email, password, timeout=15):
    """Authenticate against api.strem.io and return the user's add-on transportUrls."""
    auth_key, _user = stremio_login(email, password, timeout=timeout)
    return stremio_get_addons(auth_key, timeout=timeout)
