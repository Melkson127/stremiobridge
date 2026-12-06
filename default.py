# -*- coding: utf-8 -*-
"""Native Kodi plugin router for Stremio Bridge."""

import json
import os
import sys
from urllib.parse import parse_qs, urlencode

import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin
import xbmcvfs

from resources.lib import setup_wizard, stremio

ADDON = xbmcaddon.Addon()
ADDON_ID = ADDON.getAddonInfo("id")
HANDLE = int(sys.argv[1]) if len(sys.argv) > 1 else -1
BASE_URL = sys.argv[0] if len(sys.argv) > 0 else f"plugin://{ADDON_ID}/"


def _plugin_url(**kwargs):
    return f"{BASE_URL}?{urlencode(kwargs)}"


def _notify(title, message, icon=xbmcgui.NOTIFICATION_INFO, ms=4000):
    xbmcgui.Dialog().notification(title, message, icon, ms)


def _get_configured_urls():
    urls = []
    for idx in range(1, 7):
        val = (ADDON.getSetting(f"addon_url_{idx}") or "").strip()
        if val:
            urls.append(val)
    try:
        synced = json.loads(ADDON.getSetting("synced_addons_json") or "[]")
        for val in synced:
            if val and val not in urls:
                urls.append(val)
    except Exception:
        pass
    return urls


def _load_addons():
    timeout = int(float(ADDON.getSetting("request_timeout") or 10))
    urls = _get_configured_urls()
    addons = []
    for url in urls:
        try:
            manifest = stremio.fetch_manifest(url, timeout=timeout)
            addons.append({
                "base_url": manifest["_base_url"],
                "manifest": manifest,
            })
        except Exception as exc:
            xbmc.log(f"[{ADDON_ID}] failed manifest {url}: {exc}", xbmc.LOGWARNING)
    return addons


def action_home():
    addons = _load_addons()
    if not addons:
        li = xbmcgui.ListItem("Configurar addons Stremio (Settings)")
        xbmcplugin.addDirectoryItem(HANDLE, _plugin_url(action="open_settings"), li, isFolder=False)
    else:
        for addon in addons:
            manifest = addon["manifest"]
            addon_name = manifest.get("name") or addon["base_url"]
            for cat in manifest.get("catalogs") or []:
                c_type = cat.get("type", "movie")
                c_id = cat.get("id", "top")
                c_name = cat.get("name") or c_id
                li = xbmcgui.ListItem(f"{addon_name} - {c_name} ({c_type})")
                url = _plugin_url(
                    action="catalog",
                    base_url=addon["base_url"],
                    type=c_type,
                    id=c_id,
                )
                xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=True)

    setup_li = xbmcgui.ListItem("Executar autoconfiguração (Nimbus + TMDb Helper)")
    xbmcplugin.addDirectoryItem(HANDLE, _plugin_url(action="run_setup"), setup_li, isFolder=False)
    xbmcplugin.endOfDirectory(HANDLE)


def action_catalog(params):
    timeout = int(float(ADDON.getSetting("request_timeout") or 10))
    base_url = params.get("base_url", "")
    media_type = params.get("type", "movie")
    catalog_id = params.get("id", "top")
    skip = int(params.get("skip", 0))

    metas = stremio.get_catalog(base_url, media_type, catalog_id, skip=skip, timeout=timeout)
    xbmcplugin.setContent(HANDLE, "movies" if media_type == "movie" else "tvshows")

    for meta in metas:
        title = meta.get("name") or meta.get("id") or "Sem título"
        item_id = meta.get("id", "")
        li = xbmcgui.ListItem(title)
        info = {
            "title": title,
            "plot": meta.get("description") or "",
            "year": int(str(meta.get("releaseInfo") or "0")[:4] or 0),
        }
        li.setInfo("video", info)
        art = {}
        if meta.get("poster"):
            art["poster"] = meta["poster"]
            art["thumb"] = meta["poster"]
        if meta.get("background"):
            art["fanart"] = meta["background"]
        if art:
            li.setArt(art)

        if media_type == "movie":
            li.setProperty("IsPlayable", "true")
            url = _plugin_url(action="play", type="movie", imdb=item_id, title=title)
            xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=False)
        else:
            url = _plugin_url(action="series", base_url=base_url, id=item_id)
            xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=True)

    xbmcplugin.endOfDirectory(HANDLE)


def action_series(params):
    timeout = int(float(ADDON.getSetting("request_timeout") or 10))
    base_url = params.get("base_url", "")
    series_id = params.get("id", "")
    meta = stremio.get_meta(base_url, "series", series_id, timeout=timeout)
    xbmcplugin.setContent(HANDLE, "episodes")

    for ep in meta.get("videos") or []:
        season = ep.get("season", 1)
        episode = ep.get("episode", 1)
        ep_title = ep.get("title") or ep.get("name") or f"S{int(season):02d}E{int(episode):02d}"
        label = f"{int(season)}x{int(episode):02d} - {ep_title}"
        li = xbmcgui.ListItem(label)
        li.setProperty("IsPlayable", "true")
        li.setInfo("video", {
            "title": ep_title,
            "season": int(season),
            "episode": int(episode),
            "plot": ep.get("overview") or "",
        })
        if ep.get("thumbnail"):
            li.setArt({"thumb": ep["thumbnail"]})
        url = _plugin_url(
            action="play",
            type="series",
            imdb=series_id,
            season=season,
            episode=episode,
            title=ep_title,
        )
        xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=False)

    xbmcplugin.endOfDirectory(HANDLE)


def _resolve_failure():
    if HANDLE >= 0:
        xbmcplugin.setResolvedUrl(HANDLE, False, xbmcgui.ListItem())


def action_play(params):
    timeout = int(float(ADDON.getSetting("request_timeout") or 10))
    media_type = params.get("type", "movie")
    imdb_id = params.get("imdb", "")
    season = params.get("season")
    episode = params.get("episode")

    if not imdb_id:
        _notify("Stremio Bridge", "ID IMDb ausente para reprodução", xbmcgui.NOTIFICATION_WARNING)
        _resolve_failure()
        return

    addons = _load_addons()
    if not addons:
        _notify("Stremio Bridge", "Configure ao menos um addon Stremio nos ajustes", xbmcgui.NOTIFICATION_WARNING)
        _resolve_failure()
        return

    video_id = stremio.build_video_id(media_type, imdb_id, season, episode)
    streams = stremio.gather_streams(addons, media_type, video_id, timeout=timeout)
    if not streams:
        _notify("Stremio Bridge", "Nenhum stream HTTP encontrado", xbmcgui.NOTIFICATION_WARNING)
        _resolve_failure()
        return

    auto_first = ADDON.getSetting("auto_play_first") == "true"
    if auto_first or len(streams) == 1:
        chosen = streams[0]
    else:
        labels = [s["label"] for s in streams]
        idx = xbmcgui.Dialog().select("Selecionar fonte (Stremio Bridge)", labels)
        if idx < 0:
            _resolve_failure()
            return
        chosen = streams[idx]

    subtitles = stremio.gather_subtitles(addons, media_type, video_id, timeout=timeout)
    li = xbmcgui.ListItem(path=chosen["url"])
    if subtitles:
        li.setSubtitles([s["url"] for s in subtitles])

    if HANDLE >= 0:
        xbmcplugin.setResolvedUrl(HANDLE, True, li)
    else:
        xbmc.Player().play(chosen["url"], li)


def action_sync_stremio():
    email = (ADDON.getSetting("stremio_email") or "").strip()
    password = ADDON.getSetting("stremio_password") or ""
    if not email or not password:
        _notify("Stremio Bridge", "Informe e-mail e senha do Stremio primeiro", xbmcgui.NOTIFICATION_WARNING)
        return
    try:
        urls = stremio.stremio_login_and_sync(email, password)
        ADDON.setSetting("synced_addons_json", json.dumps(urls))
        _notify("Stremio Bridge", f"{len(urls)} addon(s) sincronizado(s) da conta Stremio")
    except Exception as exc:
        _notify("Stremio Bridge", f"Erro ao sincronizar: {exc}", xbmcgui.NOTIFICATION_ERROR)


def action_run_setup():
    try:
        setup_wizard.run_full_setup()
        ADDON.setSetting("setup_done", "true")
        _notify("Stremio Bridge", "Nimbus e TMDb Helper configurados!")
    except Exception as exc:
        _notify("Stremio Bridge", f"Erro no setup: {exc}", xbmcgui.NOTIFICATION_ERROR)


def main():
    raw_qs = sys.argv[2] if len(sys.argv) > 2 else ""
    if raw_qs.startswith("?"):
        raw_qs = raw_qs[1:]
    params = {k: v[0] for k, v in parse_qs(raw_qs).items()}
    action = params.get("action", "home")

    if action == "home":
        action_home()
    elif action == "catalog":
        action_catalog(params)
    elif action == "series":
        action_series(params)
    elif action == "play":
        action_play(params)
    elif action == "sync_stremio":
        action_sync_stremio()
    elif action == "run_setup":
        action_run_setup()
    elif action == "open_settings":
        ADDON.openSettings()


if __name__ == "__main__":
    main()
