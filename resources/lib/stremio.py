# -*- coding: utf-8 -*-
"""Lightweight HTTP+JSON client for the Stremio add-on protocol."""

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

STREMIO_API_BASE = "https://api.strem.io/api"
DEFAULT_USER_AGENT = "StremioBridge/1.0 (Kodi)"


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
    with urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return json.loads(raw)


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
    name = (stream.get("name") or addon_name or "Stream").strip()
    title = (stream.get("title") or stream.get("description") or "").strip().replace("\n", " | ")
    if title and title != name:
        return f"[{name}] {title}"
    return name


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
            addon_name = addon.get("manifest", {}).get("name") or addon["base_url"]
            try:
                streams = fut.result() or []
            except Exception:
                continue
            for st in streams:
                kodi_url = format_kodi_stream_url(st)
                if not kodi_url:
                    continue
                results.append({
                    "addon": addon_name,
                    "label": format_stream_label(st, addon_name),
                    "url": kodi_url,
                    "raw": st,
                })
    return results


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


def stremio_login_and_sync(email, password, timeout=15):
    """Authenticate against api.strem.io and return the user's add-on transportUrls."""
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

    col_resp = _http_json(
        f"{STREMIO_API_BASE}/addonCollectionGet",
        method="POST",
        payload={"type": "AddonCollectionGet", "authKey": auth_key, "update": True},
        timeout=timeout,
    )
    addons = (col_resp.get("result") or {}).get("addons") or []
    urls = []
    for entry in addons:
        t_url = entry.get("transportUrl")
        if t_url and t_url.startswith(("http://", "https://")):
            urls.append(t_url)
    return urls
