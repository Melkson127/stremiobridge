# -*- coding: utf-8 -*-
"""Persistent Continue Watching tracker and manifest cache for Stremio Bridge."""

import json
import os
import time

HISTORY_FILENAME = "watch_history.json"
PENDING_FILENAME = "current_playback.json"
MANIFEST_CACHE_FILENAME = "manifest_cache.json"
CATALOG_CACHE_FILENAME = "catalog_cache.json"
META_CACHE_FILENAME = "meta_cache.json"
MAX_HISTORY_ITEMS = 40
MAX_CACHED_CATALOGS = 24
MAX_CACHED_METAS = 400
COMPLETE_PERCENT_THRESHOLD = 90.0
DEFAULT_MANIFEST_TTL = 1800  # 30 minutes
DEFAULT_CATALOG_TTL = 3600  # 1 hour
DEFAULT_META_TTL = 604800  # 7 days


def _read_json(path, default):
    if not path or not os.path.isfile(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def _write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
    os.replace(tmp_path, path)


def make_key(media_type, imdb_id, season=None, episode=None):
    clean_type = "series" if media_type in ("series", "tv", "episode") else "movie"
    clean_id = (imdb_id or "").strip()
    if clean_type == "series" and season is not None and episode is not None:
        return f"series:{clean_id}:{int(season)}:{int(episode)}"
    return f"{clean_type}:{clean_id}"


def format_duration(seconds):
    total = max(0, int(seconds or 0))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _load_history(data_dir):
    path = os.path.join(data_dir, HISTORY_FILENAME)
    data = _read_json(path, {})
    return data if isinstance(data, dict) else {}


def _save_history(data_dir, history):
    # Trim oldest entries beyond MAX_HISTORY_ITEMS
    if len(history) > MAX_HISTORY_ITEMS:
        ordered = sorted(
            history.items(),
            key=lambda kv: float(kv[1].get("updated_at") or 0),
            reverse=True,
        )[:MAX_HISTORY_ITEMS]
        history = dict(ordered)
    _write_json(os.path.join(data_dir, HISTORY_FILENAME), history)


def set_pending_playback(data_dir, item):
    """Record the item about to play and ensure it appears in Continue Watching."""
    now = time.time()
    key = item.get("key") or make_key(
        item.get("media_type", "movie"),
        item.get("imdb", ""),
        item.get("season"),
        item.get("episode"),
    )
    history = _load_history(data_dir)
    existing = history.get(key) or {}

    record = {
        "key": key,
        "media_type": "series" if item.get("media_type") in ("series", "tv", "episode") else "movie",
        "imdb": (item.get("imdb") or existing.get("imdb") or "").strip(),
        "season": item.get("season") if item.get("season") is not None else existing.get("season"),
        "episode": item.get("episode") if item.get("episode") is not None else existing.get("episode"),
        "title": item.get("title") or existing.get("title") or "Sem título",
        "show_title": item.get("show_title") or existing.get("show_title") or "",
        "poster": item.get("poster") or existing.get("poster") or "",
        "fanart": item.get("fanart") or existing.get("fanart") or "",
        "year": item.get("year") or existing.get("year") or 0,
        "resume_time": int(item.get("resume_time", existing.get("resume_time", 0)) or 0),
        "total_time": int(item.get("total_time", existing.get("total_time", 0)) or 0),
        "percent": float(item.get("percent", existing.get("percent", 0.0)) or 0.0),
        "base_url": item.get("base_url") or existing.get("base_url") or "",
        "is_next_episode": False,
        "updated_at": now,
    }

    history[key] = record
    _save_history(data_dir, history)

    pending = dict(record)
    pending["stream_url"] = item.get("stream_url") or ""
    pending["started_at"] = now
    _write_json(os.path.join(data_dir, PENDING_FILENAME), pending)
    return record


def queue_next_episode(data_dir, next_ep):
    """Insert an upcoming episode into Continue Watching so the user can resume seamlessly."""
    if not next_ep or not next_ep.get("imdb"):
        return None
    season = next_ep.get("season")
    episode = next_ep.get("episode")
    key = make_key("series", next_ep["imdb"], season, episode)
    history = _load_history(data_dir)
    record = {
        "key": key,
        "media_type": "series",
        "imdb": str(next_ep["imdb"]).strip(),
        "season": int(season) if season is not None else 1,
        "episode": int(episode) if episode is not None else 1,
        "title": next_ep.get("title") or f"S{int(season or 1):02d}E{int(episode or 1):02d}",
        "show_title": next_ep.get("show_title") or "",
        "plot": next_ep.get("plot") or "",
        "poster": next_ep.get("poster") or next_ep.get("thumb") or "",
        "fanart": next_ep.get("fanart") or next_ep.get("thumb") or "",
        "thumb": next_ep.get("thumb") or "",
        "clearlogo": next_ep.get("clearlogo") or "",
        "year": next_ep.get("year") or 0,
        "base_url": next_ep.get("base_url") or "",
        "resume_time": 0,
        "total_time": 0,
        "percent": 0.0,
        "is_next_episode": True,
        "updated_at": time.time(),
    }
    history[key] = record
    _save_history(data_dir, history)
    return record


def get_pending_playback(data_dir):
    return _read_json(os.path.join(data_dir, PENDING_FILENAME), None)


def clear_pending_playback(data_dir):
    path = os.path.join(data_dir, PENDING_FILENAME)
    if os.path.isfile(path):
        try:
            os.remove(path)
        except OSError:
            pass


def update_progress(data_dir, item, current_time, total_time):
    """Update playback position; remove item if watched past COMPLETE_PERCENT_THRESHOLD."""
    key = item.get("key")
    if not key:
        return None
    cur = max(0.0, float(current_time or 0))
    tot = max(0.0, float(total_time or 0))
    percent = (cur / tot * 100.0) if tot > 0 else 0.0

    history = _load_history(data_dir)
    if tot >= 60 and percent >= COMPLETE_PERCENT_THRESHOLD:
        if key in history:
            del history[key]
            _save_history(data_dir, history)
        return None

    record = history.get(key) or dict(item)
    record.update({
        "title": item.get("title") or record.get("title") or "Sem título",
        "show_title": item.get("show_title") or record.get("show_title") or "",
        "poster": item.get("poster") or record.get("poster") or "",
        "fanart": item.get("fanart") or record.get("fanart") or "",
        "resume_time": int(cur),
        "total_time": int(tot),
        "percent": round(percent, 1),
        "updated_at": time.time(),
    })
    history[key] = record
    _save_history(data_dir, history)
    return record


def remove_item(data_dir, key):
    history = _load_history(data_dir)
    if key in history:
        del history[key]
        _save_history(data_dir, history)
        return True
    return False


def clear_history(data_dir):
    _save_history(data_dir, {})


def get_item(data_dir, key):
    return _load_history(data_dir).get(key)


def get_continue_watching(data_dir, media_type=None):
    history = _load_history(data_dir)
    items = list(history.values())
    if media_type in ("movie", "series"):
        items = [it for it in items if it.get("media_type") == media_type]
    items.sort(key=lambda it: float(it.get("updated_at") or 0), reverse=True)
    return items


# --- Manifest Disk Cache ---

def get_cached_manifest(data_dir, manifest_url, ttl=DEFAULT_MANIFEST_TTL):
    cache = _read_json(os.path.join(data_dir, MANIFEST_CACHE_FILENAME), {})
    entry = cache.get(manifest_url)
    if not entry:
        return None
    if time.time() - float(entry.get("ts") or 0) > ttl:
        return None
    manifest = entry.get("manifest")
    return manifest if isinstance(manifest, dict) else None


def save_cached_manifest(data_dir, manifest_url, manifest):
    path = os.path.join(data_dir, MANIFEST_CACHE_FILENAME)
    cache = _read_json(path, {})
    if not isinstance(cache, dict):
        cache = {}
    cache[manifest_url] = {"ts": time.time(), "manifest": manifest}
    _write_json(path, cache)


def invalidate_manifest_cache(data_dir, manifest_url=None):
    path = os.path.join(data_dir, MANIFEST_CACHE_FILENAME)
    if manifest_url is None:
        if os.path.isfile(path):
            try:
                os.remove(path)
            except OSError:
                pass
        return
    cache = _read_json(path, {})
    if isinstance(cache, dict) and manifest_url in cache:
        del cache[manifest_url]
        _write_json(path, cache)


# --- Catalog Disk Cache ---

def get_cached_catalog(data_dir, cache_key, ttl=DEFAULT_CATALOG_TTL, allow_stale=False):
    cache = _read_json(os.path.join(data_dir, CATALOG_CACHE_FILENAME), {})
    entry = cache.get(cache_key)
    if not entry:
        return None
    if not allow_stale and time.time() - float(entry.get("ts") or 0) > ttl:
        return None
    metas = entry.get("metas")
    return metas if isinstance(metas, list) else None


def save_cached_catalog(data_dir, cache_key, metas):
    path = os.path.join(data_dir, CATALOG_CACHE_FILENAME)
    cache = _read_json(path, {})
    if not isinstance(cache, dict):
        cache = {}
    cache[cache_key] = {"ts": time.time(), "metas": list(metas or [])}
    if len(cache) > MAX_CACHED_CATALOGS:
        ordered = sorted(
            cache.items(),
            key=lambda kv: float(kv[1].get("ts") or 0),
            reverse=True,
        )[:MAX_CACHED_CATALOGS]
        cache = dict(ordered)
    _write_json(path, cache)


# --- IMDb Metadata Enrichment Cache (Hero fanart / clearlogo / YouTube trailers) ---

def load_meta_cache(data_dir, ttl=DEFAULT_META_TTL):
    cache = _read_json(os.path.join(data_dir, META_CACHE_FILENAME), {})
    if not isinstance(cache, dict):
        return {}
    now = time.time()
    return {
        k: v.get("data")
        for k, v in cache.items()
        if isinstance(v, dict) and isinstance(v.get("data"), dict) and (now - float(v.get("ts") or 0) <= ttl)
    }


def save_meta_cache_entries(data_dir, entries):
    if not entries:
        return
    path = os.path.join(data_dir, META_CACHE_FILENAME)
    cache = _read_json(path, {})
    if not isinstance(cache, dict):
        cache = {}
    now = time.time()
    for imdb_id, data in entries.items():
        if imdb_id and isinstance(data, dict):
            cache[imdb_id] = {"ts": now, "data": data}
    if len(cache) > MAX_CACHED_METAS:
        ordered = sorted(
            cache.items(),
            key=lambda kv: float(kv[1].get("ts") or 0),
            reverse=True,
        )[:MAX_CACHED_METAS]
        cache = dict(ordered)
    _write_json(path, cache)
