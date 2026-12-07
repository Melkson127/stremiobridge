# -*- coding: utf-8 -*-
"""Native Kodi plugin router for Stremio Bridge."""

from concurrent.futures import ThreadPoolExecutor
import json
import re
import sys
import time
from urllib.parse import parse_qs, urlencode

import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin
import xbmcvfs

from resources.lib import stremio, watch_history


def _setup_wizard():
    """Lazy-import setup_wizard so fast plugin calls (widgets/catalog/play) skip sqlite/zip/ssl imports."""
    from resources.lib import setup_wizard
    return setup_wizard

ADDON = xbmcaddon.Addon()
ADDON_ID = ADDON.getAddonInfo("id")
HANDLE = int(sys.argv[1]) if len(sys.argv) > 1 else -1
BASE_URL = sys.argv[0] if len(sys.argv) > 0 else f"plugin://{ADDON_ID}/"

_TYPE_LABELS = {
    "movie": "Filmes",
    "series": "Séries",
    "anime": "Animes",
    "channel": "Canais",
    "tv": "TV",
}


def _get_data_dir():
    return xbmcvfs.translatePath(f"special://profile/addon_data/{ADDON_ID}/")


def _plugin_url(**kwargs):
    clean = {k: v for k, v in kwargs.items() if v is not None and v != ""}
    return f"{BASE_URL}?{urlencode(clean)}"


def _notify(title, message, icon=xbmcgui.NOTIFICATION_INFO, ms=4000):
    xbmcgui.Dialog().notification(title, message, icon, ms)


def _parse_year(raw_val):
    match = re.search(r"\b(\d{4})\b", str(raw_val or ""))
    return int(match.group(1)) if match else 0


def _safe_int(raw_val, default=0):
    try:
        return int(raw_val)
    except (TypeError, ValueError):
        return default


def _set_video_info(
    li,
    title="",
    plot="",
    year=0,
    season=None,
    episode=None,
    media_type=None,
    show_title="",
    resume_time=0,
    total_time=0,
    imdb_id="",
    trailer="",
    rating=0.0,
    genres=None,
    duration=0,
):
    """Populate video metadata using Kodi 21 InfoTagVideo when available, with legacy fallback."""
    if hasattr(li, "getVideoInfoTag"):
        tag = li.getVideoInfoTag()
        if title:
            tag.setTitle(title)
        if show_title and hasattr(tag, "setTvShowTitle"):
            tag.setTvShowTitle(show_title)
        if plot:
            tag.setPlot(plot)
        if year:
            tag.setYear(int(year))
        if season is not None:
            tag.setSeason(int(season))
        if episode is not None:
            tag.setEpisode(int(episode))
        if media_type:
            tag.setMediaType(media_type)
        if imdb_id:
            if hasattr(tag, "setIMDBNumber"):
                tag.setIMDBNumber(imdb_id)
            if hasattr(tag, "setUniqueIDs"):
                tag.setUniqueIDs({"imdb": imdb_id}, "imdb")
        if trailer and hasattr(tag, "setTrailer"):
            tag.setTrailer(trailer)
        if rating and hasattr(tag, "setRating"):
            try:
                tag.setRating(float(rating))
            except (TypeError, ValueError):
                pass
        if genres and hasattr(tag, "setGenres"):
            tag.setGenres(list(genres))
        if duration and hasattr(tag, "setDuration"):
            tag.setDuration(int(duration))
        if resume_time and total_time and hasattr(tag, "setResumePoint"):
            tag.setResumePoint(float(resume_time), float(total_time))
        return

    info = {}
    if title:
        info["title"] = title
    if show_title:
        info["tvshowtitle"] = show_title
    if plot:
        info["plot"] = plot
    if year:
        info["year"] = int(year)
    if season is not None:
        info["season"] = int(season)
    if episode is not None:
        info["episode"] = int(episode)
    if media_type:
        info["mediatype"] = media_type
    if imdb_id:
        info["imdbnumber"] = imdb_id
    if trailer:
        info["trailer"] = trailer
    if rating:
        try:
            info["rating"] = float(rating)
        except (TypeError, ValueError):
            pass
    if genres:
        info["genre"] = list(genres)
    if duration:
        info["duration"] = int(duration)
    if info and hasattr(li, "setInfo"):
        li.setInfo("video", info)


def _apply_addon_art(li, logo="", background="", fallback_icon="DefaultAddonVideo.png"):
    """Apply addon logo and background fanart to a Kodi ListItem."""
    art = {}
    icon_img = (logo or "").strip() or fallback_icon
    art["icon"] = icon_img
    art["thumb"] = icon_img
    if logo:
        art["poster"] = logo
    if background:
        art["fanart"] = background
        art["landscape"] = background
    if hasattr(li, "setArt"):
        li.setArt(art)


def _get_configured_urls():
    urls = []
    seen = set()
    for idx in range(1, 7):
        val = (ADDON.getSetting(f"addon_url_{idx}") or "").strip()
        norm = stremio.manifest_url_for(val)
        if norm and norm not in seen:
            seen.add(norm)
            urls.append(norm)
    try:
        synced = json.loads(ADDON.getSetting("synced_addons_json") or "[]")
        for val in synced:
            norm = stremio.manifest_url_for(val)
            if norm and norm not in seen:
                seen.add(norm)
                urls.append(norm)
    except Exception:
        pass
    return urls


def _save_addon_url(manifest_url):
    """Store a normalized manifest URL in the first empty manual slot (or synced list if slots 1..6 are full)."""
    norm = stremio.manifest_url_for(manifest_url)
    if not norm:
        return False
    existing = _get_configured_urls()
    if norm in existing:
        return True
    for idx in range(1, 7):
        val = (ADDON.getSetting(f"addon_url_{idx}") or "").strip()
        if not val:
            ADDON.setSetting(f"addon_url_{idx}", norm)
            return True
    try:
        synced = json.loads(ADDON.getSetting("synced_addons_json") or "[]")
    except Exception:
        synced = []
    if norm not in synced:
        synced.append(norm)
        ADDON.setSetting("synced_addons_json", json.dumps(synced))
    return True


def _remove_addon_url(manifest_url):
    """Remove a manifest URL from manual slots and synced list."""
    target = stremio.manifest_url_for(manifest_url)
    removed = False
    for idx in range(1, 7):
        val = (ADDON.getSetting(f"addon_url_{idx}") or "").strip()
        if stremio.manifest_url_for(val) == target:
            ADDON.setSetting(f"addon_url_{idx}", "")
            removed = True
    try:
        synced = json.loads(ADDON.getSetting("synced_addons_json") or "[]")
        new_synced = [u for u in synced if stremio.manifest_url_for(u) != target]
        if len(new_synced) != len(synced):
            ADDON.setSetting("synced_addons_json", json.dumps(new_synced))
            removed = True
    except Exception:
        pass
    return removed


def _replace_addon_url(old_url, new_url):
    """Replace an existing addon URL with a new normalized manifest URL."""
    old_norm = stremio.manifest_url_for(old_url)
    new_norm = stremio.manifest_url_for(new_url)
    for idx in range(1, 7):
        val = (ADDON.getSetting(f"addon_url_{idx}") or "").strip()
        if stremio.manifest_url_for(val) == old_norm:
            ADDON.setSetting(f"addon_url_{idx}", new_norm)
            return True
    _remove_addon_url(old_norm)
    return _save_addon_url(new_norm)


def _fetch_manifest_cached(url, timeout=10, use_cache=True):
    data_dir = _get_data_dir()
    if use_cache:
        cached = watch_history.get_cached_manifest(data_dir, url)
        if cached:
            return cached
    manifest = stremio.fetch_manifest(url, timeout=timeout)
    try:
        watch_history.save_cached_manifest(data_dir, url, manifest)
    except Exception:
        pass
    return manifest


def _load_addons(use_cache=True):
    timeout = int(float(ADDON.getSetting("request_timeout") or 10))
    urls = _get_configured_urls()
    addons = []
    for url in urls:
        try:
            manifest = _fetch_manifest_cached(url, timeout=timeout, use_cache=use_cache)
            addons.append({
                "url": url,
                "base_url": manifest["_base_url"],
                "manifest": manifest,
            })
        except Exception as exc:
            xbmc.log(f"[{ADDON_ID}] failed manifest {url}: {exc}", xbmc.LOGWARNING)
    return addons


def _describe_addon_capabilities(manifest):
    resources = manifest.get("resources") or []
    res_names = {
        r if isinstance(r, str) else (r.get("name") or "")
        for r in resources
    }
    caps = []
    catalogs = manifest.get("catalogs") or []
    if catalogs:
        caps.append(f"{len(catalogs)} catálogo(s)")
    if "stream" in res_names:
        caps.append("Streams")
    if "subtitles" in res_names:
        caps.append("Legendas")
    return " • ".join(caps) if caps else "Ativo"


def action_home():
    xbmcplugin.setContent(HANDLE, "videos")
    data_dir = _get_data_dir()
    in_progress = watch_history.get_continue_watching(data_dir)
    if in_progress:
        cw_label = f"[B][COLOR FFFFD54F]Continuar Assistindo[/COLOR][/B]  [COLOR grey]• {len(in_progress)} item(ns)[/COLOR]"
        cw_li = xbmcgui.ListItem(cw_label)
        first_item = in_progress[0]
        _set_video_info(
            cw_li,
            title="Continuar Assistindo",
            plot="Retome filmes e episódios exatamente de onde você parou.",
        )
        _apply_addon_art(
            cw_li,
            logo=first_item.get("poster") or "",
            background=first_item.get("fanart") or "",
            fallback_icon="DefaultInProgressShows.png",
        )
        xbmcplugin.addDirectoryItem(HANDLE, _plugin_url(action="continue_watching"), cw_li, isFolder=True)

    addons = _load_addons(use_cache=True)

    for addon in addons:
        manifest = addon["manifest"]
        addon_name = stremio.clean_display_text(manifest.get("name") or addon["base_url"])
        logo = (manifest.get("logo") or "").strip()
        background = (manifest.get("background") or "").strip()
        description = stremio.clean_display_text(manifest.get("description") or "")
        version = manifest.get("version") or ""
        catalogs = manifest.get("catalogs") or []

        if catalogs:
            cat_count = len(catalogs)
            cat_word = "catálogo" if cat_count == 1 else "catálogos"
            label = f"[B]{addon_name}[/B]  [COLOR FF4FC3F7]• {cat_count} {cat_word}[/COLOR]"
            plot = description or f"Explore os catálogos do addon {addon_name}."
            if version:
                plot = f"{plot}\n\nVersão: {version}"
            li = xbmcgui.ListItem(label)
            _set_video_info(li, title=addon_name, plot=plot)
            _apply_addon_art(li, logo=logo, background=background)
            url = _plugin_url(action="addon", base_url=addon["base_url"])
            xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=True)
        else:
            label = f"[B]{addon_name}[/B]  [COLOR FF81C784]• Ativo (streams)[/COLOR]"
            plot = description or (
                f"Addon {addon_name} ativo para reprodução de streams. "
                "Navegue pelos menus Filmes ou Séries na tela inicial."
            )
            li = xbmcgui.ListItem(label)
            _set_video_info(li, title=addon_name, plot=plot)
            _apply_addon_art(li, logo=logo, background=background)
            xbmcplugin.addDirectoryItem(HANDLE, _plugin_url(action="addon_options", url=addon["url"]), li, isFolder=False)

    manage_label = (
        f"[B][COLOR FF4FC3F7]Gerenciar Addons Stremio[/COLOR][/B]  [COLOR grey]• {len(addons)} ativo(s) • Adicionar / Remover[/COLOR]"
        if addons
        else "[B][COLOR FF4FC3F7]+ Adicionar seu primeiro Addon Stremio[/COLOR][/B]"
    )
    manage_li = xbmcgui.ListItem(manage_label)
    _set_video_info(
        manage_li,
        title="Gerenciar Addons Stremio",
        plot="Adicione addons colando o link manifest.json (com carregamento imediato da imagem/logo), sincronize sua conta Stremio ou remova addons.",
    )
    _apply_addon_art(manage_li, fallback_icon="DefaultAddSource.png")
    xbmcplugin.addDirectoryItem(HANDLE, _plugin_url(action="manage_addons"), manage_li, isFolder=True)

    config_li = xbmcgui.ListItem("[B]Configurações e Autoconfiguração[/B]  [COLOR grey]• Nimbus, Trailers Rápidos e Ajustes[/COLOR]")
    _set_video_info(
        config_li,
        title="Configurações e Autoconfiguração",
        plot="Configure a velocidade dos trailers na Home, reprodução automática, skin Nimbus, TMDb Helper, YouTube e ajustes avançados.",
    )
    _apply_addon_art(config_li, fallback_icon="DefaultAddonService.png")
    xbmcplugin.addDirectoryItem(HANDLE, _plugin_url(action="config_menu"), config_li, isFolder=True)
    xbmcplugin.endOfDirectory(HANDLE)


def action_continue_watching(params):
    """Display in-progress movies and series episodes with native Kodi resume bars."""
    media_filter = params.get("type")
    data_dir = _get_data_dir()
    items = watch_history.get_continue_watching(data_dir, media_type=media_filter)
    meta_cache = watch_history.load_meta_cache(data_dir)

    content = "movies" if media_filter == "movie" else ("episodes" if media_filter == "series" else "movies")
    xbmcplugin.setContent(HANDLE, content)

    for it in items:
        mtype = it.get("media_type", "movie")
        imdb_id = (it.get("imdb") or "").strip()
        cm = meta_cache.get(imdb_id) or {}
        title = it.get("title") or "Sem título"
        show_title = it.get("show_title") or ""
        season = it.get("season")
        episode = it.get("episode")
        resume_time = _safe_int(it.get("resume_time"), 0)
        total_time = _safe_int(it.get("total_time"), 0)
        percent = float(it.get("percent") or 0.0)

        if mtype == "series" and season is not None and episode is not None:
            ep_tag = f"{int(season)}x{int(episode):02d}"
            label = f"{show_title} - {ep_tag} - {title}" if show_title and show_title.lower() not in title.lower() else f"{ep_tag} - {title}"
        else:
            label = title

        if resume_time > 0 and total_time > 0:
            plot = f"Continuar de {watch_history.format_duration(resume_time)} / {watch_history.format_duration(total_time)} ({int(round(percent))}%)"
        elif resume_time > 0:
            plot = f"Continuar de {watch_history.format_duration(resume_time)}"
        else:
            plot = "Assistido recentemente no Stremio Bridge"

        li = xbmcgui.ListItem(label)
        li.setProperty("IsPlayable", "true")
        _set_video_info(
            li,
            title=title,
            show_title=show_title,
            plot=plot,
            year=_safe_int(it.get("year") or _parse_year(cm.get("releaseInfo")), 0),
            season=_safe_int(season) if season is not None else None,
            episode=_safe_int(episode) if episode is not None else None,
            media_type="episode" if mtype == "series" else "movie",
            resume_time=resume_time,
            total_time=total_time,
            imdb_id=imdb_id if imdb_id.startswith("tt") else "",
            trailer=cm.get("trailer") or "",
            rating=cm.get("imdbRating") or 0.0,
            genres=cm.get("genres") or None,
        )
        poster = it.get("poster") or cm.get("poster") or ""
        fanart = it.get("fanart") or cm.get("background") or poster
        art = {}
        if poster:
            art["poster"] = poster
            art["thumb"] = poster
            art["icon"] = poster
        if fanart:
            art["fanart"] = fanart
            art["landscape"] = fanart
        if cm.get("logo"):
            art["clearlogo"] = cm["logo"]
        if art and hasattr(li, "setArt"):
            li.setArt(art)
        else:
            _apply_addon_art(li, fallback_icon="DefaultVideo.png")
        if hasattr(li, "addContextMenuItems"):
            li.addContextMenuItems([
                (
                    "Remover de Continuar Assistindo",
                    f"RunPlugin({_plugin_url(action='remove_continue', key=it['key'])})",
                ),
                (
                    "Limpar toda a lista Continuar Assistindo",
                    f"RunPlugin({_plugin_url(action='clear_continue')})",
                ),
            ])

        play_url = _plugin_url(
            action="play",
            type=mtype,
            imdb=it.get("imdb", ""),
            season=season,
            episode=episode,
            title=title,
            showname=show_title,
            year=it.get("year") or "",
            poster=it.get("poster") or "",
            fanart=it.get("fanart") or "",
        )
        xbmcplugin.addDirectoryItem(HANDLE, play_url, li, isFolder=False)

    xbmcplugin.endOfDirectory(HANDLE)


def action_remove_continue(params):
    key = params.get("key", "")
    if key and watch_history.remove_item(_get_data_dir(), key):
        _notify("Continuar Assistindo", "Item removido da lista")
        xbmc.executebuiltin("Container.Refresh")


def action_clear_continue():
    if xbmcgui.Dialog().yesno("Continuar Assistindo", "Deseja limpar todos os itens em andamento?"):
        watch_history.clear_history(_get_data_dir())
        _notify("Continuar Assistindo", "Lista limpa")
        xbmc.executebuiltin("Container.Refresh")


def action_manage_addons():
    """Visual Addon Manager screen where adding a link immediately loads and displays the addon's image."""
    xbmcplugin.setContent(HANDLE, "videos")

    add_li = xbmcgui.ListItem("[B][COLOR FF4FC3F7]+ Adicionar Addon por Link (manifest.json)[/COLOR][/B]")
    _set_video_info(
        add_li,
        title="Adicionar Addon por Link",
        plot="Cole a URL manifest.json do addon Stremio. O nome, a imagem (logo) e os catálogos serão carregados automaticamente.",
    )
    _apply_addon_art(add_li, fallback_icon="DefaultAddSource.png")
    xbmcplugin.addDirectoryItem(HANDLE, _plugin_url(action="add_addon"), add_li, isFolder=False)

    sync_li = xbmcgui.ListItem("[B][COLOR FF80CBC4]Sincronizar Addons da Conta Stremio[/COLOR][/B]")
    _set_video_info(
        sync_li,
        title="Sincronizar Conta Stremio",
        plot="Importe automaticamente todos os addons HTTP da sua conta Stremio (api.strem.io) com suas respectivas imagens.",
    )
    _apply_addon_art(sync_li, fallback_icon="DefaultNetwork.png")
    xbmcplugin.addDirectoryItem(HANDLE, _plugin_url(action="sync_stremio_prompt"), sync_li, isFolder=False)

    timeout = int(float(ADDON.getSetting("request_timeout") or 10))
    for url in _get_configured_urls():
        try:
            manifest = _fetch_manifest_cached(url, timeout=timeout, use_cache=True)
            name = stremio.clean_display_text(manifest.get("name") or url)
            logo = (manifest.get("logo") or "").strip()
            background = (manifest.get("background") or "").strip()
            version = manifest.get("version") or ""
            description = stremio.clean_display_text(manifest.get("description") or "")
            caps = _describe_addon_capabilities(manifest)

            label = f"[B]{name}[/B]  [COLOR FF81C784]• {caps}[/COLOR]"
            plot_lines = [description] if description else []
            if version:
                plot_lines.append(f"Versão: {version}")
            plot_lines.append(f"URL: {url}")
            plot_lines.append("Clique para abrir catálogos, testar, editar ou remover.")

            li = xbmcgui.ListItem(label)
            _set_video_info(li, title=name, plot="\n".join(plot_lines))
            _apply_addon_art(li, logo=logo, background=background)
            xbmcplugin.addDirectoryItem(HANDLE, _plugin_url(action="addon_options", url=url), li, isFolder=False)
        except Exception as exc:
            li = xbmcgui.ListItem(f"[B][COLOR FFEF5350]Erro ao carregar:[/COLOR][/B] {url}")
            _set_video_info(li, title=url, plot=f"Não foi possível carregar o manifest.json:\n{exc}\n\nClique para editar ou remover.")
            _apply_addon_art(li, fallback_icon="DefaultIconError.png")
            xbmcplugin.addDirectoryItem(HANDLE, _plugin_url(action="addon_options", url=url), li, isFolder=False)

    xbmcplugin.endOfDirectory(HANDLE)


def action_add_addon():
    """Prompt for a Stremio manifest URL, fetch its manifest + logo immediately, save it, and refresh."""
    raw_url = xbmcgui.Dialog().input("Cole o link manifest.json do addon Stremio")
    raw_url = (raw_url or "").strip()
    if not raw_url:
        return

    norm_url = stremio.manifest_url_for(raw_url)
    timeout = int(float(ADDON.getSetting("request_timeout") or 10))
    try:
        manifest = _fetch_manifest_cached(norm_url, timeout=timeout, use_cache=False)
    except Exception as exc:
        _notify("Stremio Bridge", f"Link inválido ou offline: {exc}", xbmcgui.NOTIFICATION_ERROR, 5000)
        return

    _save_addon_url(norm_url)
    addon_name = stremio.clean_display_text(manifest.get("name") or norm_url)
    logo = (manifest.get("logo") or "").strip() or xbmcgui.NOTIFICATION_INFO
    caps = _describe_addon_capabilities(manifest)
    try:
        _setup_wizard().refresh_nimbus_widgets(reload_skin=True)
    except Exception as exc:
        xbmc.log(f"[{ADDON_ID}] refresh_nimbus_widgets warning: {exc}", xbmc.LOGWARNING)
    _notify(addon_name, f"Addon adicionado na Home! ({caps})", icon=logo, ms=5000)
    xbmc.executebuiltin("Container.Refresh")


def action_addon_options(params):
    """Display an action dialog with the addon's logo to browse, test, edit, or remove a configured addon."""
    url = (params.get("url") or "").strip()
    if not url:
        return

    timeout = int(float(ADDON.getSetting("request_timeout") or 10))
    manifest = None
    try:
        manifest = _fetch_manifest_cached(url, timeout=timeout, use_cache=True)
    except Exception:
        manifest = None

    addon_name = stremio.clean_display_text((manifest or {}).get("name") or url)
    logo = ((manifest or {}).get("logo") or "").strip()
    catalogs = (manifest or {}).get("catalogs") or []

    options = []
    if manifest and catalogs:
        options.append(("open", "[B]Abrir catálogos[/B]", f"{len(catalogs)} catálogo(s) disponíveis", logo or "DefaultAddonVideo.png"))
    options.append(("test", "[B]Testar conexão e recarregar imagem[/B]", url, logo or "DefaultNetwork.png"))
    options.append(("edit", "[B]Editar link (manifest.json)[/B]", "Alterar URL e recarregar o logo do addon", "DefaultAddonService.png"))
    options.append(("remove", "[B][COLOR FFEF5350]Remover addon[/COLOR][/B]", f"Remover {addon_name} do Stremio Bridge", "DefaultIconError.png"))

    items = []
    for _, label1, label2, icon in options:
        try:
            li = xbmcgui.ListItem(label=label1, label2=label2)
        except TypeError:
            li = xbmcgui.ListItem(label1)
        _apply_addon_art(li, logo=icon, fallback_icon="DefaultAddonVideo.png")
        items.append(li)

    dlg = xbmcgui.Dialog()
    try:
        choice = dlg.select(addon_name, items, useDetails=True)
    except TypeError:
        choice = dlg.select(addon_name, [o[1] for o in options])

    if choice < 0:
        return

    action_key = options[choice][0]
    if action_key == "open" and manifest:
        target = _plugin_url(action="addon", base_url=manifest["_base_url"])
        xbmc.executebuiltin(f"Container.Update({target})")
    elif action_key == "test":
        try:
            fresh = _fetch_manifest_cached(url, timeout=timeout, use_cache=False)
            fname = stremio.clean_display_text(fresh.get("name") or url)
            flogo = (fresh.get("logo") or "").strip() or xbmcgui.NOTIFICATION_INFO
            _notify(fname, f"Online! {_describe_addon_capabilities(fresh)}", icon=flogo, ms=4500)
            xbmc.executebuiltin("Container.Refresh")
        except Exception as exc:
            _notify("Stremio Bridge", f"Falha ao conectar: {exc}", xbmcgui.NOTIFICATION_ERROR, 5000)
    elif action_key == "edit":
        new_url = xbmcgui.Dialog().input("Editar URL manifest.json", defaultt=url)
        new_url = (new_url or "").strip()
        if not new_url:
            return
        norm_new = stremio.manifest_url_for(new_url)
        try:
            fresh = _fetch_manifest_cached(norm_new, timeout=timeout, use_cache=False)
        except Exception as exc:
            _notify("Stremio Bridge", f"Link inválido ou offline: {exc}", xbmcgui.NOTIFICATION_ERROR, 5000)
            return
        watch_history.invalidate_manifest_cache(_get_data_dir(), url)
        _replace_addon_url(url, norm_new)
        try:
            _setup_wizard().refresh_nimbus_widgets(reload_skin=True)
        except Exception:
            pass
        fname = stremio.clean_display_text(fresh.get("name") or norm_new)
        flogo = (fresh.get("logo") or "").strip() or xbmcgui.NOTIFICATION_INFO
        _notify(fname, f"Link atualizado! ({_describe_addon_capabilities(fresh)})", icon=flogo, ms=4500)
        xbmc.executebuiltin("Container.Refresh")
    elif action_key == "remove":
        if xbmcgui.Dialog().yesno("Remover addon", f"Deseja remover '{addon_name}' do Stremio Bridge?"):
            _remove_addon_url(url)
            watch_history.invalidate_manifest_cache(_get_data_dir(), url)
            try:
                _setup_wizard().refresh_nimbus_widgets(reload_skin=True)
            except Exception:
                pass
            _notify("Stremio Bridge", f"{addon_name} removido")
            xbmc.executebuiltin("Container.Refresh")


def action_config_menu():
    """Clean visual configuration menu for addons, fast trailers, playback, and auto-setup."""
    xbmcplugin.setContent(HANDLE, "videos")

    addon_count = len(_get_configured_urls())
    trailer_delay = _safe_int(ADDON.getSetting("trailer_delay_secs"), 3) or 3
    auto_play = ADDON.getSetting("auto_play_first") == "true"

    entries = [
        (
            f"[B][COLOR FF4FC3F7]Gerenciar Addons Stremio[/COLOR][/B]  [COLOR grey]• {addon_count} configurado(s)[/COLOR]",
            "Adicione links manifest.json vendo a imagem/logo imediatamente, sincronize sua conta Stremio ou remova addons.",
            "DefaultAddSource.png",
            _plugin_url(action="manage_addons"),
            True,
        ),
        (
            f"[B]Velocidade dos Trailers na Home[/B]  [COLOR FF80CBC4]• Atual: {trailer_delay}s (720p H.264 Rápido)[/COLOR]",
            "Escolha o tempo de espera para iniciar trailers na Home e otimize o YouTube em 720p H.264/AAC (sem AV1/VP9/4K).",
            "DefaultMovies.png",
            _plugin_url(action="trailer_speed"),
            False,
        ),
        (
            f"[B]Seleção de Fontes[/B]  [COLOR FF81C784]• {'Automática (1ª fonte)' if auto_play else 'Manual (lista detalhada)'}[/COLOR]",
            "Alterna entre escolher manualmente a fonte (com qualidade, áudio e logo) ou reproduzir automaticamente a melhor fonte.",
            "DefaultVideoPlaylists.png",
            _plugin_url(action="toggle_autoplay"),
            False,
        ),
        (
            "[B]Executar Autoconfiguração Completa[/B]  [COLOR grey]• Nimbus + Listas + Continuar + Trailers[/COLOR]",
            "Reaplica skin Nimbus, todas as listas de Filmes e Séries, aba Continuar Assistindo, TMDb Helper em PT-BR e YouTube otimizado.",
            "DefaultAddonProgram.png",
            _plugin_url(action="run_setup"),
            False,
        ),
        (
            "[B]Ajustes Avançados do Addon[/B]  [COLOR grey]• Timeout, URLs e Conta Stremio[/COLOR]",
            "Abre a janela nativa de ajustes do Kodi organizada por categorias.",
            "DefaultAddonService.png",
            _plugin_url(action="open_settings"),
            False,
        ),
    ]

    for label, plot, icon, url, is_folder in entries:
        li = xbmcgui.ListItem(label)
        _set_video_info(li, title=stremio.clean_display_text(label), plot=plot)
        _apply_addon_art(li, fallback_icon=icon)
        xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=is_folder)

    xbmcplugin.endOfDirectory(HANDLE)


def action_trailer_speed():
    """Quick visual selector to configure fast & smooth Home trailers (delay + YouTube H.264 720p)."""
    choices = [
        ("3", "2", "[B][COLOR FF4FC3F7]Equilibrado (3 segundos - Recomendado)[/COLOR][/B]", "Evita travamentos ao rolar os menus • 720p H.264/AAC otimizado"),
        ("2", "2", "[B]Rápido (2 segundos)[/B]", "Inicia após 2s em 720p H.264/AAC otimizado"),
        ("4", "2", "[B]Suave (4 segundos)[/B]", "Máxima fluidez nos menus; inicia trailer apenas ao parar no título"),
        ("1", "1", "[B]Apenas com 1 clique[/B]", "Não inicia automaticamente; menus 100% leves"),
        ("1", "0", "[B][COLOR grey]Desativar trailers na Home[/COLOR][/B]", "Mantém os trailers desligados para máxima performance"),
    ]
    items = []
    for _, _, label1, label2 in choices:
        try:
            li = xbmcgui.ListItem(label=label1, label2=label2)
        except TypeError:
            li = xbmcgui.ListItem(label1)
        _apply_addon_art(li, fallback_icon="DefaultMovies.png")
        items.append(li)

    dlg = xbmcgui.Dialog()
    try:
        idx = dlg.select("Velocidade dos Trailers na Home", items, useDetails=True)
    except TypeError:
        idx = dlg.select("Velocidade dos Trailers na Home", [c[2] for c in choices])
    if idx < 0:
        return

    delay_s, mode, _, _ = choices[idx]
    ADDON.setSetting("trailer_delay_secs", delay_s)
    try:
        _setup_wizard().apply_trailer_speed(trailer_delay_secs=int(delay_s), trailer_mode=mode)
        msg = "Trailers desativados" if mode == "0" else f"Trailers configurados ({delay_s}s • 720p H.264)!"
        _notify("Stremio Bridge", msg)
    except Exception as exc:
        _notify("Stremio Bridge", f"Erro ao aplicar trailers: {exc}", xbmcgui.NOTIFICATION_ERROR)
    xbmc.executebuiltin("Container.Refresh")


def action_toggle_autoplay():
    current = ADDON.getSetting("auto_play_first") == "true"
    new_val = "false" if current else "true"
    ADDON.setSetting("auto_play_first", new_val)
    msg = "Reprodução automática ativada" if new_val == "true" else "Seleção manual detalhada ativada"
    _notify("Stremio Bridge", msg)
    xbmc.executebuiltin("Container.Refresh")


def action_addon(params):
    """Display all catalogs belonging to a single configured Stremio add-on with its branding."""
    timeout = int(float(ADDON.getSetting("request_timeout") or 10))
    base_url = params.get("base_url", "")
    manifest = _fetch_manifest_cached(stremio.manifest_url_for(base_url), timeout=timeout, use_cache=True)

    addon_name = stremio.clean_display_text(manifest.get("name") or base_url)
    logo = (manifest.get("logo") or "").strip()
    background = (manifest.get("background") or "").strip()
    description = stremio.clean_display_text(manifest.get("description") or "")

    xbmcplugin.setContent(HANDLE, "videos")
    for cat in manifest.get("catalogs") or []:
        c_type = cat.get("type", "movie")
        c_id = cat.get("id", "top")
        c_name = stremio.clean_display_text(cat.get("name") or c_id)
        type_label = _TYPE_LABELS.get(c_type, c_type.capitalize())

        label = f"[B]{c_name}[/B]  [COLOR FF90CAF9]• {type_label}[/COLOR]"
        li = xbmcgui.ListItem(label)
        _set_video_info(
            li,
            title=c_name,
            plot=f"Catálogo {c_name} ({type_label}) de {addon_name}.\n\n{description}".strip(),
        )
        _apply_addon_art(li, logo=logo, background=background)
        url = _plugin_url(
            action="catalog",
            base_url=manifest["_base_url"],
            type=c_type,
            id=c_id,
            logo=logo,
            bg=background,
        )
        xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=True)

    xbmcplugin.endOfDirectory(HANDLE)


def action_catalog(params):
    timeout = int(float(ADDON.getSetting("request_timeout") or 10))
    base_url = params.get("base_url", "")
    media_type = params.get("type", "movie")
    catalog_id = params.get("id", "top")
    skip = _safe_int(params.get("skip", 0), 0)
    fallback_logo = params.get("logo", "")
    fallback_bg = params.get("bg", "")

    data_dir = _get_data_dir()
    cache_key = f"v2|{stremio.normalize_base_url(base_url)}|{media_type}|{catalog_id}"
    metas = watch_history.get_cached_catalog(data_dir, cache_key) if skip == 0 else None
    if metas is None:
        raw_metas = stremio.get_catalog(base_url, media_type, catalog_id, skip=skip, timeout=timeout)
        meta_cache = watch_history.load_meta_cache(data_dir)
        metas = stremio.enrich_catalog_metas(
            raw_metas,
            media_type,
            cache_get=meta_cache.get,
            cache_save=lambda entries: watch_history.save_meta_cache_entries(data_dir, entries),
            timeout=min(5, timeout),
        )
        if skip == 0 and metas:
            try:
                watch_history.save_cached_catalog(data_dir, cache_key, metas)
            except Exception:
                pass
    xbmcplugin.setContent(HANDLE, "movies" if media_type == "movie" else "tvshows")

    for meta in metas:
        title = stremio.clean_display_text(meta.get("name") or meta.get("id") or "Sem título")
        item_id = str(meta.get("id") or "").strip()
        year = _parse_year(meta.get("releaseInfo") or meta.get("year"))
        trailer_url = stremio.extract_youtube_trailer_url(meta)
        rating = meta.get("imdbRating") or 0.0
        genres = meta.get("genres") or None
        duration = stremio.parse_runtime_seconds(meta.get("runtime"))

        li = xbmcgui.ListItem(title)
        _set_video_info(
            li,
            title=title,
            plot=stremio.clean_display_text(meta.get("description") or ""),
            year=year,
            media_type="movie" if media_type == "movie" else "tvshow",
            imdb_id=item_id if item_id.startswith("tt") else "",
            trailer=trailer_url,
            rating=rating,
            genres=genres,
            duration=duration,
        )
        art = {}
        poster = (meta.get("poster") or "").strip() or fallback_logo
        bg = (meta.get("background") or "").strip() or fallback_bg or poster
        clearlogo = (meta.get("logo") or "").strip()
        if poster:
            art["poster"] = poster
            art["thumb"] = poster
            art["icon"] = poster
        if bg:
            art["fanart"] = bg
            art["landscape"] = bg
        if clearlogo:
            art["clearlogo"] = clearlogo
        if art:
            li.setArt(art)

        if media_type == "movie":
            li.setProperty("IsPlayable", "true")
            url = _plugin_url(
                action="play",
                type="movie",
                imdb=item_id,
                title=title,
                year=year or "",
                poster=poster,
                fanart=bg,
            )
            xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=False)
        else:
            url = _plugin_url(
                action="series",
                base_url=base_url,
                id=item_id,
                showname=title,
                logo=poster,
                bg=bg,
            )
            xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=True)

    xbmcplugin.endOfDirectory(HANDLE)


def action_series(params):
    timeout = int(float(ADDON.getSetting("request_timeout") or 10))
    base_url = params.get("base_url", "")
    series_id = params.get("id", "")
    fallback_logo = params.get("logo", "")
    fallback_bg = params.get("bg", "")
    meta = stremio.get_meta(base_url, "series", series_id, timeout=timeout)
    xbmcplugin.setContent(HANDLE, "episodes")

    show_title = stremio.clean_display_text(meta.get("name") or params.get("showname") or "")
    series_bg = meta.get("background") or fallback_bg
    series_poster = meta.get("poster") or fallback_logo

    for ep in meta.get("videos") or []:
        season = _safe_int(ep.get("season"), 1)
        episode = _safe_int(ep.get("episode"), 1)
        ep_title = stremio.clean_display_text(ep.get("title") or ep.get("name") or f"S{season:02d}E{episode:02d}")
        label = f"{season}x{episode:02d} - {ep_title}"
        li = xbmcgui.ListItem(label)
        li.setProperty("IsPlayable", "true")
        _set_video_info(
            li,
            title=ep_title,
            show_title=show_title,
            plot=stremio.clean_display_text(ep.get("overview") or ""),
            season=season,
            episode=episode,
            media_type="episode",
        )
        art = {}
        thumb = ep.get("thumbnail") or series_poster
        if thumb:
            art["thumb"] = thumb
            art["icon"] = thumb
        if series_bg:
            art["fanart"] = series_bg
        if art:
            li.setArt(art)
        url = _plugin_url(
            action="play",
            type="series",
            imdb=series_id,
            season=season,
            episode=episode,
            title=ep_title,
            showname=show_title,
            poster=thumb,
            fanart=series_bg,
        )
        xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=False)

    xbmcplugin.endOfDirectory(HANDLE)


def _resolve_failure():
    if HANDLE >= 0:
        xbmcplugin.setResolvedUrl(HANDLE, False, xbmcgui.ListItem())


def _create_progress_dialog(heading, message):
    if not hasattr(xbmcgui, "DialogProgress"):
        return None
    try:
        dlg = xbmcgui.DialogProgress()
        dlg.create(heading, message)
        return dlg
    except Exception:
        return None


def _close_progress_dialog(dlg):
    if dlg is not None:
        try:
            dlg.close()
        except Exception:
            pass


def _select_stream_dialog(streams, title=""):
    """Show a rich two-line Kodi selection dialog with quality/audio badges and addon logos."""
    heading = f"Fontes disponíveis ({len(streams)}) • {title}" if title else f"Selecionar fonte ({len(streams)})"
    dialog_items = []
    for st in streams:
        label1 = st.get("display_label") or st.get("label") or "Stream"
        label2 = st.get("display_label2") or st.get("addon") or ""
        try:
            item = xbmcgui.ListItem(label=label1, label2=label2)
        except TypeError:
            item = xbmcgui.ListItem(label1)
        _apply_addon_art(item, logo=st.get("logo") or "", fallback_icon="DefaultVideo.png")
        dialog_items.append(item)

    dlg = xbmcgui.Dialog()
    try:
        return dlg.select(heading, dialog_items, useDetails=True)
    except TypeError:
        return dlg.select(heading, [st["label"] for st in streams])


def _stop_nimbus_trailer():
    """Clear Nimbus's TrailerPlaying flag and stop any background Home trailer before opening a movie."""
    try:
        xbmc.executebuiltin("Skin.Reset(TrailerPlaying)")
    except Exception:
        pass
    try:
        player = xbmc.Player()
        if hasattr(player, "isPlaying") and player.isPlaying():
            player.stop()
    except Exception:
        pass


def _set_loading_overlay(title=""):
    """Tell service.py to keep a live DialogProgressBG visible while VideoPlayer demuxes the stream."""
    if not hasattr(xbmcgui, "Window"):
        return
    try:
        win = xbmcgui.Window(10000)
        if title:
            win.setProperty("stremiobridge.loading_title", str(title))
            win.setProperty("stremiobridge.loading_ts", str(time.time()))
        else:
            win.clearProperty("stremiobridge.loading_title")
            win.clearProperty("stremiobridge.loading_ts")
    except Exception:
        pass


def _probe_stream_with_progress(chosen, display_name, timeout=8):
    """Pre-resolve redirects and check HTTP/media health inside a visible DialogProgress."""
    pdiag = _create_progress_dialog(
        "Conectando ao servidor",
        f"Verificando fonte para {display_name}...",
    )
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(stremio.probe_stream_url, chosen["url"], timeout)
            pct = 15
            while not fut.done():
                if pdiag and pdiag.iscanceled():
                    return {"ok": False, "canceled": True, "error": "Cancelado"}
                if pdiag and pct < 90:
                    pct += 8
                    pdiag.update(pct, f"Verificando disponibilidade da fonte ({display_name})...")
                time.sleep(0.15)
            result = fut.result()
            if pdiag and result.get("ok"):
                pdiag.update(100, "Fonte validada! Abrindo player...")
            return result
    finally:
        _close_progress_dialog(pdiag)


def action_play(params):
    timeout = int(float(ADDON.getSetting("request_timeout") or 10))
    media_type = params.get("type", "movie")
    imdb_id = params.get("imdb", "")
    season = params.get("season")
    episode = params.get("episode")
    title = stremio.clean_display_text(params.get("title", ""))
    show_title = stremio.clean_display_text(params.get("showname", ""))
    poster = (params.get("poster") or "").strip()
    fanart = (params.get("fanart") or "").strip()
    year = _safe_int(params.get("year"), 0)

    if not imdb_id:
        _notify("Stremio Bridge", "ID IMDb ausente para reprodução", xbmcgui.NOTIFICATION_WARNING)
        _resolve_failure()
        return

    # Stop any Home background trailer & clear Nimbus's TrailerPlaying flag so busy/fullscreen work cleanly
    _stop_nimbus_trailer()

    display_name = f"{show_title} • {title}" if (show_title and title and show_title.lower() not in title.lower()) else (title or show_title or imdb_id)
    pdiag = _create_progress_dialog("Stremio Bridge", f"Buscando fontes para {display_name}...")

    try:
        if pdiag:
            pdiag.update(20, "Carregando addons configurados...")
        addons = _load_addons(use_cache=True)
        if not addons:
            _close_progress_dialog(pdiag)
            _notify("Stremio Bridge", "Configure ao menos um addon Stremio nos ajustes", xbmcgui.NOTIFICATION_WARNING)
            _resolve_failure()
            return

        video_id = stremio.build_video_id(media_type, imdb_id, season, episode)
        if pdiag:
            pdiag.update(45, f"Consultando {len(addons)} addon(s) para {display_name}...")

        # Fetch streams and subtitles concurrently so playback starts faster
        with ThreadPoolExecutor(max_workers=2) as pool:
            streams_fut = pool.submit(stremio.gather_streams, addons, media_type, video_id, timeout)
            subs_fut = pool.submit(stremio.gather_subtitles, addons, media_type, video_id, timeout)

            pct = 50
            while not streams_fut.done():
                if pdiag and pdiag.iscanceled():
                    _close_progress_dialog(pdiag)
                    _resolve_failure()
                    return
                if pdiag and pct < 85:
                    pct += 5
                    pdiag.update(pct, f"Aguardando resposta dos servidores ({display_name})...")
                time.sleep(0.15)

            streams = streams_fut.result() or []
            if not streams:
                _close_progress_dialog(pdiag)
                _notify("Stremio Bridge", "Nenhum stream HTTP encontrado", xbmcgui.NOTIFICATION_WARNING)
                _resolve_failure()
                return

            if pdiag:
                pdiag.update(95, f"{len(streams)} fonte(s) encontrada(s)!")
            _close_progress_dialog(pdiag)
            pdiag = None

            auto_first = ADDON.getSetting("auto_play_first") == "true"
            probe_timeout = min(8, max(5, timeout))
            chosen = None
            probe_info = None

            if auto_first or len(streams) == 1:
                for candidate in streams[:4]:
                    res = _probe_stream_with_progress(candidate, display_name, timeout=probe_timeout)
                    if res.get("canceled"):
                        _resolve_failure()
                        return
                    if res.get("ok"):
                        chosen = candidate
                        probe_info = res
                        break
                    xbmc.log(
                        f"[{ADDON_ID}] skipping unavailable source ({res.get('error')}): {candidate['url']}",
                        xbmc.LOGWARNING,
                    )
                if chosen is None:
                    _notify("Stremio Bridge", "Nenhuma fonte respondeu no momento", xbmcgui.NOTIFICATION_ERROR)
                    _resolve_failure()
                    return
            else:
                failed_indices = set()
                while True:
                    picker_streams = []
                    for i, st in enumerate(streams):
                        if i in failed_indices:
                            marked = dict(st)
                            marked["display_label"] = f"[COLOR FFEF5350][OFFLINE][/COLOR] {st.get('display_label') or st['label']}"
                            picker_streams.append(marked)
                        else:
                            picker_streams.append(st)

                    idx = _select_stream_dialog(picker_streams, title=display_name)
                    if idx < 0:
                        _resolve_failure()
                        return

                    candidate = streams[idx]
                    res = _probe_stream_with_progress(candidate, display_name, timeout=probe_timeout)
                    if res.get("canceled"):
                        _resolve_failure()
                        return
                    if res.get("ok"):
                        chosen = candidate
                        probe_info = res
                        break

                    failed_indices.add(idx)
                    err_msg = res.get("error") or "Servidor indisponível"
                    _notify(
                        "Fonte indisponível",
                        f"{err_msg} • Escolha outra opção",
                        icon=xbmcgui.NOTIFICATION_WARNING,
                        ms=4000,
                    )

            try:
                subtitles = subs_fut.result(timeout=2) or []
            except Exception:
                subtitles = []
    finally:
        _close_progress_dialog(pdiag)

    final_url = (probe_info or {}).get("final_url") or chosen["url"]
    mime_type = (probe_info or {}).get("content_type") or ""

    # Record in Continue Watching and check if there is an existing resume point
    data_dir = _get_data_dir()
    item_key = watch_history.make_key(media_type, imdb_id, season, episode)
    existing = watch_history.get_item(data_dir, item_key) or {}
    resume_time = _safe_int(existing.get("resume_time"), 0)

    watch_history.set_pending_playback(
        data_dir,
        {
            "key": item_key,
            "media_type": media_type,
            "imdb": imdb_id,
            "season": _safe_int(season) if season is not None else None,
            "episode": _safe_int(episode) if episode is not None else None,
            "title": title or chosen["label"],
            "show_title": show_title,
            "poster": poster or chosen.get("logo") or "",
            "fanart": fanart,
            "year": year,
            "stream_url": final_url,
            "resume_time": resume_time,
        },
    )

    li = xbmcgui.ListItem(label=title or chosen["label"], path=final_url)
    if hasattr(li, "setContentLookup"):
        li.setContentLookup(False)
    if mime_type and hasattr(li, "setMimeType"):
        li.setMimeType(mime_type)
    _set_video_info(
        li,
        title=title or chosen["label"],
        show_title=show_title,
        year=year,
        season=_safe_int(season) if season is not None else None,
        episode=_safe_int(episode) if episode is not None else None,
        media_type="movie" if media_type == "movie" else "episode",
        resume_time=resume_time,
        total_time=_safe_int(existing.get("total_time"), 0),
        imdb_id=imdb_id if str(imdb_id).startswith("tt") else "",
    )
    if resume_time > 10 and hasattr(li, "setProperty"):
        li.setProperty("StartOffset", str(resume_time))
    if poster or chosen.get("logo"):
        _apply_addon_art(li, logo=poster or chosen.get("logo") or "", background=fanart, fallback_icon="DefaultVideo.png")
    if subtitles:
        li.setSubtitles([s["url"] for s in subtitles])

    # Ensure TrailerPlaying stays clear and activate service.py's live DialogProgressBG while VideoPlayer buffers
    _stop_nimbus_trailer()
    _set_loading_overlay(display_name)

    if HANDLE >= 0:
        xbmcplugin.setResolvedUrl(HANDLE, True, li)
    else:
        xbmc.Player().play(final_url, li)


def action_sync_stremio(prompt_if_empty=False):
    email = (ADDON.getSetting("stremio_email") or "").strip()
    password = ADDON.getSetting("stremio_password") or ""
    if prompt_if_empty:
        dlg = xbmcgui.Dialog()
        email = (dlg.input("E-mail da conta Stremio", defaultt=email) or "").strip()
        if not email:
            return
        password = dlg.input(
            "Senha da conta Stremio",
            defaultt=password,
            option=getattr(xbmcgui, "ALPHANUM_HIDE_INPUT", 0),
        ) or ""
        if not password:
            return
        ADDON.setSetting("stremio_email", email)
        ADDON.setSetting("stremio_password", password)

    if not email or not password:
        _notify("Stremio Bridge", "Informe e-mail e senha do Stremio primeiro", xbmcgui.NOTIFICATION_WARNING)
        return
    try:
        urls = stremio.stremio_login_and_sync(email, password)
        ADDON.setSetting("synced_addons_json", json.dumps(urls))
        watch_history.invalidate_manifest_cache(_get_data_dir())
        try:
            _setup_wizard().refresh_nimbus_widgets(reload_skin=True)
        except Exception:
            pass
        _notify("Stremio Bridge", f"{len(urls)} addon(s) sincronizado(s) na Home!")
        xbmc.executebuiltin("Container.Refresh")
    except Exception as exc:
        _notify("Stremio Bridge", f"Erro ao sincronizar: {exc}", xbmcgui.NOTIFICATION_ERROR)


def action_run_setup():
    try:
        _setup_wizard().run_full_setup()
        ADDON.setSetting("setup_done", "true")
        _notify("Stremio Bridge", "Nimbus, Listas, Continuar Assistindo e Trailers configurados!")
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
    elif action == "continue_watching":
        action_continue_watching(params)
    elif action == "remove_continue":
        action_remove_continue(params)
    elif action == "clear_continue":
        action_clear_continue()
    elif action == "manage_addons":
        action_manage_addons()
    elif action == "add_addon":
        action_add_addon()
    elif action == "addon_options":
        action_addon_options(params)
    elif action == "config_menu":
        action_config_menu()
    elif action == "trailer_speed":
        action_trailer_speed()
    elif action == "toggle_autoplay":
        action_toggle_autoplay()
    elif action == "addon":
        action_addon(params)
    elif action == "catalog":
        action_catalog(params)
    elif action == "series":
        action_series(params)
    elif action == "play":
        action_play(params)
    elif action == "sync_stremio":
        action_sync_stremio(prompt_if_empty=False)
    elif action == "sync_stremio_prompt":
        action_sync_stremio(prompt_if_empty=True)
    elif action == "run_setup":
        action_run_setup()
    elif action == "open_settings":
        ADDON.openSettings()
        watch_history.invalidate_manifest_cache(_get_data_dir())
        try:
            _setup_wizard().refresh_nimbus_widgets(reload_skin=True)
        except Exception:
            pass
        xbmc.executebuiltin("Container.Refresh")


if __name__ == "__main__":
    main()
