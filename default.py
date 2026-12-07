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

from resources.lib import stream_picker, stremio, watch_history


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
    premiered="",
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
            if hasattr(tag, "setPlotOutline"):
                tag.setPlotOutline(plot)
        if year:
            tag.setYear(int(year))
        if premiered:
            if hasattr(tag, "setPremiered"):
                tag.setPremiered(premiered)
            if hasattr(tag, "setFirstAired"):
                tag.setFirstAired(premiered)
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
        info["plotoutline"] = plot
    if year:
        info["year"] = int(year)
    if premiered:
        info["premiered"] = premiered
        info["aired"] = premiered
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

        if it.get("is_next_episode"):
            extra_plot = stremio.clean_display_text(it.get("plot") or "")
            plot = f"Próximo episódio na fila\n\n{extra_plot}".strip()
        elif resume_time > 0 and total_time > 0:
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

    connected = (ADDON.getSetting("stremio_connected_account") or "").strip()
    has_session = bool((ADDON.getSetting("stremio_auth_key") or "").strip())
    if has_session:
        sync_label = f"[B][COLOR FF80CBC4]Sincronizar Conta Stremio ({connected or 'Conectada'})[/COLOR][/B]"
        sync_plot = "Sincronize seus addons HTTP com 1 clique ou gerencie a conta Stremio conectada (Facebook, Google ou E-mail)."
    else:
        sync_label = "[B][COLOR FF80CBC4]Conectar / Sincronizar Conta Stremio[/COLOR][/B]"
        sync_plot = "Conecte via Código/QR Code (Facebook, Google, E-mail), AuthKey ou E-mail/Senha para importar seus addons HTTP."

    sync_li = xbmcgui.ListItem(sync_label)
    _set_video_info(
        sync_li,
        title="Sincronizar Conta Stremio",
        plot=sync_plot,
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


_QUALITY_OPTIONS = [
    ("any", "Qualquer (melhor disponível)", "Seleciona automaticamente a maior qualidade disponível"),
    ("4k", "4K (2160p)", "Prioriza fontes Ultra HD / 4K"),
    ("1080p", "1080p (Full HD)", "Alta qualidade com ótima fluidez e compatibilidade"),
    ("720p", "720p (HD)", "Carregamento mais rápido em conexões modestas"),
    ("sd", "SD (480p)", "Fontes mais leves / SD"),
]

_LANGUAGE_OPTIONS = [
    ("any", "Qualquer idioma", "Aceita qualquer idioma disponível"),
    ("dublado", "Dublado (PT-BR)", "Prioriza áudio em Português (Dublado ou Dual Áudio)"),
    ("dual", "Dual Áudio", "Apenas fontes com Dual Áudio / Multi"),
    ("legendado", "Legendado", "Apenas fontes legendadas"),
    ("original", "Original / Inglês", "Áudio original / Inglês (ou Dual Áudio)"),
]


def _get_auto_select_prefs():
    auto_enabled = ADDON.getSetting("auto_play_first") == "true"
    pref_addon = (ADDON.getSetting("preferred_addon") or "").strip()
    pref_quality = (ADDON.getSetting("preferred_quality") or "any").strip().lower() or "any"
    pref_lang = (ADDON.getSetting("preferred_language") or "any").strip().lower() or "any"
    return auto_enabled, pref_addon, pref_quality, pref_lang


def _option_label(options, key, default_label):
    for k, lbl, _ in options:
        if k == key:
            return lbl
    return default_label


def _format_auto_select_criteria(pref_addon, pref_quality, pref_lang):
    parts = []
    if pref_addon:
        parts.append(pref_addon)
    if pref_quality and pref_quality != "any":
        parts.append(_option_label(_QUALITY_OPTIONS, pref_quality, pref_quality.upper()))
    if pref_lang and pref_lang != "any":
        parts.append(_option_label(_LANGUAGE_OPTIONS, pref_lang, pref_lang))
    return " • ".join(parts) if parts else "Melhor fonte disponível"


def action_config_menu():
    """Clean visual configuration menu for addons, fast trailers, auto-selection, and auto-setup."""
    xbmcplugin.setContent(HANDLE, "videos")

    addon_count = len(_get_configured_urls())
    trailer_delay = _safe_int(ADDON.getSetting("trailer_delay_secs"), 2) or 2
    auto_enabled, pref_addon, pref_quality, pref_lang = _get_auto_select_prefs()
    if auto_enabled:
        criteria = _format_auto_select_criteria(pref_addon, pref_quality, pref_lang)
        auto_summary = f"Automática ({criteria})"
    else:
        auto_summary = "Manual (lista detalhada)"

    entries = [
        (
            f"[B][COLOR FF4FC3F7]Gerenciar Addons Stremio[/COLOR][/B]  [COLOR grey]• {addon_count} configurado(s)[/COLOR]",
            "Adicione links manifest.json vendo a imagem/logo imediatamente, sincronize sua conta Stremio ou remova addons.",
            "DefaultAddSource.png",
            _plugin_url(action="manage_addons"),
            True,
        ),
        (
            f"[B]Seleção Automática de Fontes[/B]  [COLOR FF81C784]• {auto_summary}[/COLOR]",
            "Configure escolha automática por addon, qualidade e idioma. Se a 1ª fonte falhar tenta a próxima com os mesmos filtros e, se todas falharem, abre a listagem.",
            "DefaultVideoPlaylists.png",
            _plugin_url(action="auto_select_menu"),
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
            "[B]Executar Autoconfiguração Completa[/B]  [COLOR grey]• Nimbus + Listas + Continuar + Trailers[/COLOR]",
            "Reaplica skin Nimbus, aba Home unificada com listas dos addons, Continuar Assistindo, TMDb Helper em PT-BR e YouTube otimizado.",
            "DefaultAddonProgram.png",
            _plugin_url(action="run_setup"),
            False,
        ),
        (
            "[B][COLOR FF80CBC4]Gerenciar Configurações pelo Celular (QR Code)[/COLOR][/B]",
            "Gera um QR Code para editar conta Stremio, URLs de addons e opções de reprodução direto do navegador do celular.",
            "DefaultNetwork.png",
            _plugin_url(action="web_config"),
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


def action_auto_select_menu():
    """Visual configuration menu for automatic source selection by addon, quality, and language."""
    xbmcplugin.setContent(HANDLE, "videos")
    auto_enabled, pref_addon, pref_quality, pref_lang = _get_auto_select_prefs()

    mode_badge = "[COLOR FF81C784]Ativado (Automático)[/COLOR]" if auto_enabled else "[COLOR grey]Desativado (Manual)[/COLOR]"
    addon_label = pref_addon or "Qualquer addon"
    quality_label = _option_label(_QUALITY_OPTIONS, pref_quality, "Qualquer (melhor disponível)")
    lang_label = _option_label(_LANGUAGE_OPTIONS, pref_lang, "Qualquer idioma")

    entries = [
        (
            f"[B]Modo de Reprodução[/B]  •  {mode_badge}",
            "Quando ativado, tenta automaticamente todas as fontes que batem com Addon + Qualidade + Idioma abaixo. Se todas falharem, abre a listagem completa.",
            "DefaultVideoPlaylists.png",
            _plugin_url(action="toggle_autoplay"),
        ),
        (
            f"[B]Addon Preferido[/B]  [COLOR FF4FC3F7]• {addon_label}[/COLOR]",
            "Escolha qual addon Stremio deve ser priorizado na reprodução automática (ou 'Qualquer addon').",
            "DefaultAddonVideo.png",
            _plugin_url(action="pick_pref_addon"),
        ),
        (
            f"[B]Qualidade Preferida[/B]  [COLOR FFFFD54F]• {quality_label}[/COLOR]",
            "Escolha a resolução desejada (ex.: 1080p Full HD, 4K, 720p ou Qualquer).",
            "DefaultMovies.png",
            _plugin_url(action="pick_pref_quality"),
        ),
        (
            f"[B]Idioma / Áudio Preferido[/B]  [COLOR FF80CBC4]• {lang_label}[/COLOR]",
            "Escolha o áudio desejado (ex.: Dublado PT-BR, Dual Áudio, Legendado, Original ou Qualquer).",
            "DefaultAddonSubtitles.png",
            _plugin_url(action="pick_pref_language"),
        ),
        (
            "[B][COLOR grey]Limpar Filtros (Voltar para Qualquer)[/COLOR][/B]",
            "Remove as restrições de addon, qualidade e idioma.",
            "DefaultIconInfo.png",
            _plugin_url(action="reset_auto_prefs"),
        ),
    ]

    for label, plot, icon, url in entries:
        li = xbmcgui.ListItem(label)
        _set_video_info(li, title=stremio.clean_display_text(label), plot=plot)
        _apply_addon_art(li, fallback_icon=icon)
        xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=False)

    xbmcplugin.endOfDirectory(HANDLE)


def action_pick_pref_addon():
    """Visual picker for preferred Stremio addon (with addon logos)."""
    addons = _load_addons(use_cache=True)
    options = [("", "[B]Qualquer addon[/B]", "Usa fontes de todos os addons configurados", "DefaultAddonVideo.png")]
    for a in addons:
        manifest = a.get("manifest") or {}
        name = stremio.clean_display_text(manifest.get("name") or a.get("base_url") or "")
        logo = (manifest.get("logo") or "").strip() or "DefaultAddonVideo.png"
        if name:
            options.append((name, f"[B]{name}[/B]", a.get("url") or "", logo))

    items = []
    for _, l1, l2, icon in options:
        try:
            li = xbmcgui.ListItem(label=l1, label2=l2)
        except TypeError:
            li = xbmcgui.ListItem(l1)
        _apply_addon_art(li, logo=icon, fallback_icon="DefaultAddonVideo.png")
        items.append(li)

    dlg = xbmcgui.Dialog()
    try:
        idx = dlg.select("Addon Preferido (Seleção Automática)", items, useDetails=True)
    except TypeError:
        idx = dlg.select("Addon Preferido (Seleção Automática)", [o[1] for o in options])
    if idx < 0:
        return

    chosen_val = options[idx][0]
    ADDON.setSetting("preferred_addon", chosen_val)
    if chosen_val and ADDON.getSetting("auto_play_first") != "true":
        ADDON.setSetting("auto_play_first", "true")
    _notify("Seleção Automática", f"Addon preferido: {chosen_val or 'Qualquer addon'}")
    xbmc.executebuiltin("Container.Refresh")


def action_pick_pref_quality():
    """Visual picker for preferred video quality."""
    items = []
    for _, l1, l2 in _QUALITY_OPTIONS:
        try:
            li = xbmcgui.ListItem(label=f"[B]{l1}[/B]", label2=l2)
        except TypeError:
            li = xbmcgui.ListItem(l1)
        _apply_addon_art(li, fallback_icon="DefaultMovies.png")
        items.append(li)

    dlg = xbmcgui.Dialog()
    try:
        idx = dlg.select("Qualidade Preferida (Seleção Automática)", items, useDetails=True)
    except TypeError:
        idx = dlg.select("Qualidade Preferida (Seleção Automática)", [o[1] for o in _QUALITY_OPTIONS])
    if idx < 0:
        return

    chosen_key, chosen_lbl, _ = _QUALITY_OPTIONS[idx]
    ADDON.setSetting("preferred_quality", chosen_key)
    if chosen_key != "any" and ADDON.getSetting("auto_play_first") != "true":
        ADDON.setSetting("auto_play_first", "true")
    _notify("Seleção Automática", f"Qualidade preferida: {chosen_lbl}")
    xbmc.executebuiltin("Container.Refresh")


def action_pick_pref_language():
    """Visual picker for preferred audio/subtitle language."""
    items = []
    for _, l1, l2 in _LANGUAGE_OPTIONS:
        try:
            li = xbmcgui.ListItem(label=f"[B]{l1}[/B]", label2=l2)
        except TypeError:
            li = xbmcgui.ListItem(l1)
        _apply_addon_art(li, fallback_icon="DefaultAddonSubtitles.png")
        items.append(li)

    dlg = xbmcgui.Dialog()
    try:
        idx = dlg.select("Idioma / Áudio Preferido (Seleção Automática)", items, useDetails=True)
    except TypeError:
        idx = dlg.select("Idioma / Áudio Preferido (Seleção Automática)", [o[1] for o in _LANGUAGE_OPTIONS])
    if idx < 0:
        return

    chosen_key, chosen_lbl, _ = _LANGUAGE_OPTIONS[idx]
    ADDON.setSetting("preferred_language", chosen_key)
    if chosen_key != "any" and ADDON.getSetting("auto_play_first") != "true":
        ADDON.setSetting("auto_play_first", "true")
    _notify("Seleção Automática", f"Idioma preferido: {chosen_lbl}")
    xbmc.executebuiltin("Container.Refresh")


def action_reset_auto_prefs():
    ADDON.setSetting("preferred_addon", "")
    ADDON.setSetting("preferred_quality", "any")
    ADDON.setSetting("preferred_language", "any")
    _notify("Seleção Automática", "Filtros limpos (Qualquer addon, qualidade e idioma)")
    xbmc.executebuiltin("Container.Refresh")


def action_trailer_speed():
    """Quick visual selector to configure fast & zero-freeze async Home trailers."""
    choices = [
        ("1", "2", "[B][COLOR FF4FC3F7]Rápido (1 segundo - Recomendado)[/COLOR][/B]", "Inicia rapidamente após 1s ao parar em um título • 720p H.264/AAC"),
        ("2", "2", "[B]Suave (2 segundos)[/B]", "Espera 2s antes de iniciar o trailer"),
        ("3", "2", "[B]Equilibrado (3 segundos)[/B]", "Inicia apenas ao parar mais tempo no título"),
        ("1", "1", "[B]Apenas com 1 clique[/B]", "Não inicia automaticamente; menus 100% leves"),
        ("1", "0", "[B][COLOR grey]Desativar trailers na Home[/COLOR][/B]", "Mantém os trailers desligados"),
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
        try:
            raw_metas = stremio.get_catalog(base_url, media_type, catalog_id, skip=skip, timeout=timeout)
        except Exception as exc:
            xbmc.log(
                f"[plugin.video.stremiobridge] Catalog fetch failed ({base_url}/{media_type}/{catalog_id}): {exc}",
                xbmc.LOGWARNING,
            )
            metas = watch_history.get_cached_catalog(data_dir, cache_key, allow_stale=True) if skip == 0 else None
            if metas is None:
                xbmcplugin.setContent(HANDLE, "movies" if media_type == "movie" else "tvshows")
                xbmcplugin.endOfDirectory(HANDLE, succeeded=True)
                return
        else:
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
                clearlogo=clearlogo,
            )
            xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=True)

    # Pagination: offer next page when catalog returned a full page of items
    if metas and len(metas) >= 20:
        next_skip = skip + len(metas)
        next_li = xbmcgui.ListItem(f"[B][COLOR FF4FC3F7]Próxima página →[/COLOR][/B]  [COLOR grey](a partir do item {next_skip + 1})[/COLOR]")
        _set_video_info(
            next_li,
            title="Próxima página",
            plot="Carregar mais títulos deste catálogo.",
        )
        _apply_addon_art(next_li, logo=fallback_logo, background=fallback_bg, fallback_icon="DefaultFolder.png")
        next_url = _plugin_url(
            action="catalog",
            base_url=base_url,
            type=media_type,
            id=catalog_id,
            skip=next_skip,
            logo=fallback_logo,
            bg=fallback_bg,
        )
        xbmcplugin.addDirectoryItem(HANDLE, next_url, next_li, isFolder=True)

    xbmcplugin.endOfDirectory(HANDLE)


def _format_aired_date(raw_val):
    match = re.search(r"(\d{4}-\d{2}-\d{2})", str(raw_val or ""))
    return match.group(1) if match else ""


def _render_episodes_directory(meta, base_url, series_id, season_num, episodes, fallback_poster="", fallback_bg="", fallback_clearlogo=""):
    """Render episodes as rich 16:9 preview cards (FlixScape) with scene stills, synopses, and resume bars."""
    xbmcplugin.setContent(HANDLE, "episodes")
    if hasattr(xbmcplugin, "setPluginCategory"):
        xbmcplugin.setPluginCategory(HANDLE, f"Season {season_num}")

    show_title = stremio.clean_display_text(meta.get("name") or "")
    series_plot = stremio.clean_display_text(meta.get("description") or "")
    series_bg = (meta.get("background") or "").strip() or fallback_bg
    series_poster = (meta.get("poster") or "").strip() or fallback_poster
    series_logo = (meta.get("logo") or "").strip() or fallback_clearlogo
    series_genres = stremio.translate_genres(meta.get("genres") or [])
    series_duration = stremio.parse_runtime_seconds(meta.get("runtime"))
    series_rating = meta.get("imdbRating") or 0.0
    series_year = _parse_year(meta.get("releaseInfo") or meta.get("year"))
    data_dir = _get_data_dir()

    for ep in episodes:
        s_num = _safe_int(ep.get("_season", ep.get("season")), season_num)
        e_num = _safe_int(ep.get("_episode", ep.get("episode") if ep.get("episode") is not None else ep.get("number")), 1)
        ep_title = stremio.clean_display_text(ep.get("title") or ep.get("name") or f"Episódio {e_num}")
        ep_plot = stremio.clean_display_text(ep.get("overview") or ep.get("description") or series_plot)
        aired = _format_aired_date(ep.get("released") or ep.get("firstAired"))
        ep_year = _parse_year(aired) or series_year
        ep_rating = ep.get("rating") or series_rating
        try:
            if float(ep_rating or 0) <= 0:
                ep_rating = series_rating
        except (TypeError, ValueError):
            ep_rating = series_rating

        item_key = watch_history.make_key("series", series_id, s_num, e_num)
        existing = watch_history.get_item(data_dir, item_key) or {}
        resume_time = _safe_int(existing.get("resume_time"), 0)
        total_time = _safe_int(existing.get("total_time"), 0)

        label = f"{s_num}x{e_num:02d} • {ep_title}"
        li = xbmcgui.ListItem(label)
        li.setProperty("IsPlayable", "true")
        _set_video_info(
            li,
            title=ep_title,
            show_title=show_title,
            plot=ep_plot or f"{show_title} • Temporada {s_num}, Episódio {e_num}",
            year=ep_year,
            season=s_num,
            episode=e_num,
            media_type="episode",
            imdb_id=series_id if str(series_id).startswith("tt") else "",
            rating=ep_rating,
            genres=series_genres or None,
            duration=series_duration,
            premiered=aired,
            resume_time=resume_time,
            total_time=total_time,
        )

        # Populate 16:9 episode preview still across thumb/landscape/fanart so Nimbus FlixScape cards shine
        ep_thumb = (ep.get("thumbnail") or "").strip() or series_bg or series_poster
        art = {}
        if ep_thumb:
            art["thumb"] = ep_thumb
            art["icon"] = ep_thumb
            art["landscape"] = ep_thumb
            art["fanart"] = ep_thumb
        if series_bg:
            art["tvshow.fanart"] = series_bg
        if series_poster:
            art["poster"] = series_poster
            art["tvshow.poster"] = series_poster
        if series_logo:
            art["clearlogo"] = series_logo
            art["tvshow.clearlogo"] = series_logo
        if art:
            li.setArt(art)

        url = _plugin_url(
            action="play",
            type="series",
            imdb=series_id,
            season=s_num,
            episode=e_num,
            title=ep_title,
            showname=show_title,
            year=ep_year or "",
            poster=series_poster or ep_thumb,
            fanart=ep_thumb or series_bg,
            base_url=base_url,
        )
        xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=False)

    xbmcplugin.endOfDirectory(HANDLE)


def action_series(params):
    """Display series grouped into rich Season cards (Flix), or episodes directly for single-season shows."""
    timeout = int(float(ADDON.getSetting("request_timeout") or 10))
    base_url = params.get("base_url", "")
    series_id = params.get("id", "")
    fallback_logo = params.get("logo", "")
    fallback_bg = params.get("bg", "")
    fallback_clearlogo = params.get("clearlogo", "")

    meta = stremio.get_series_meta_enriched(base_url, series_id, timeout=timeout)
    if not meta.get("name") and params.get("showname"):
        meta["name"] = params["showname"]

    seasons = stremio.group_series_seasons(meta)
    if len(seasons) == 1:
        s_num, eps = seasons[0]
        _render_episodes_directory(
            meta, base_url, series_id, s_num, eps,
            fallback_poster=fallback_logo, fallback_bg=fallback_bg, fallback_clearlogo=fallback_clearlogo,
        )
        return

    show_title = stremio.clean_display_text(meta.get("name") or params.get("showname") or "")
    series_plot = stremio.clean_display_text(meta.get("description") or "")
    series_bg = (meta.get("background") or "").strip() or fallback_bg
    series_poster = (meta.get("poster") or "").strip() or fallback_logo
    series_logo = (meta.get("logo") or "").strip() or fallback_clearlogo
    series_genres = stremio.translate_genres(meta.get("genres") or [])
    series_rating = meta.get("imdbRating") or 0.0
    series_year = _parse_year(meta.get("releaseInfo") or meta.get("year"))
    trailer_url = stremio.extract_youtube_trailer_url(meta)

    xbmcplugin.setContent(HANDLE, "seasons")
    if hasattr(xbmcplugin, "setPluginCategory"):
        xbmcplugin.setPluginCategory(HANDLE, show_title)

    for s_num, eps in seasons:
        season_label = "Especiais" if s_num == 0 else f"Temporada {s_num}"
        first_ep = eps[0] if eps else {}
        first_aired = _format_aired_date(first_ep.get("released") or first_ep.get("firstAired"))
        season_year = _parse_year(first_aired) or series_year
        first_ep_title = stremio.clean_display_text(first_ep.get("title") or first_ep.get("name") or "")
        first_ep_thumb = (first_ep.get("thumbnail") or "").strip()

        ep_word = "episódio" if len(eps) == 1 else "episódios"
        plot_parts = [f"{season_label} • {len(eps)} {ep_word}"]
        if first_ep_title:
            plot_parts.append(f"Primeiro episódio: {s_num}x{first_ep.get('_episode', 1):02d} - {first_ep_title}")
        if series_plot:
            plot_parts.append(series_plot)
        season_plot = "\n\n".join(plot_parts)

        li = xbmcgui.ListItem(season_label)
        if hasattr(li, "setProperty"):
            li.setProperty("TotalEpisodes", str(len(eps)))
            li.setProperty("UnWatchedEpisodes", str(len(eps)))
        _set_video_info(
            li,
            title=season_label,
            show_title=show_title,
            plot=season_plot,
            year=season_year,
            season=s_num,
            media_type="season",
            imdb_id=series_id if str(series_id).startswith("tt") else "",
            trailer=trailer_url,
            rating=series_rating,
            genres=series_genres or None,
            premiered=first_aired,
        )

        art = {}
        hero_img = first_ep_thumb or series_bg or series_poster
        if series_poster:
            art["poster"] = series_poster
            art["tvshow.poster"] = series_poster
            art["thumb"] = series_poster
            art["icon"] = series_poster
        elif hero_img:
            art["thumb"] = hero_img
            art["icon"] = hero_img
        if hero_img:
            art["fanart"] = hero_img
            art["landscape"] = hero_img
        if series_bg:
            art["tvshow.fanart"] = series_bg
        if series_logo:
            art["clearlogo"] = series_logo
            art["tvshow.clearlogo"] = series_logo
        if art:
            li.setArt(art)

        url = _plugin_url(
            action="season",
            base_url=base_url,
            id=series_id,
            season=s_num,
            showname=show_title,
            logo=series_poster,
            bg=series_bg,
            clearlogo=series_logo,
        )
        xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=True)

    xbmcplugin.endOfDirectory(HANDLE)


def action_season(params):
    """Display all episodes of a chosen season as 16:9 preview cards with synopses."""
    timeout = int(float(ADDON.getSetting("request_timeout") or 10))
    base_url = params.get("base_url", "")
    series_id = params.get("id", "")
    season_num = _safe_int(params.get("season"), 1)
    fallback_logo = params.get("logo", "")
    fallback_bg = params.get("bg", "")
    fallback_clearlogo = params.get("clearlogo", "")

    meta = stremio.get_series_meta_enriched(base_url, series_id, timeout=timeout)
    if not meta.get("name") and params.get("showname"):
        meta["name"] = params["showname"]

    seasons = dict(stremio.group_series_seasons(meta))
    episodes = seasons.get(season_num) or []
    _render_episodes_directory(
        meta, base_url, series_id, season_num, episodes,
        fallback_poster=fallback_logo, fallback_bg=fallback_bg, fallback_clearlogo=fallback_clearlogo,
    )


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


def _select_stream_dialog(streams, title="", poster="", fanart="", initial_addon=""):
    """Open custom StreamPicker modal with addon filter badges (falls back to Dialog.select if unavailable)."""
    addon_path = ""
    try:
        addon_path = ADDON.getAddonInfo("path") or ""
    except Exception:
        addon_path = ""
    return stream_picker.pick_stream(
        streams,
        title=title,
        poster=poster,
        fanart=fanart,
        addon_path=addon_path,
        initial_addon=initial_addon,
    )


def _stop_nimbus_trailer():
    """Clear Nimbus's TrailerPlaying flag, cancel any pending async trailer, and stop background playback."""
    try:
        if hasattr(xbmcgui, "Window"):
            xbmcgui.Window(10000).clearProperty("stremiobridge.trailer_req")
    except Exception:
        pass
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


def _probe_stream_with_progress(chosen, display_name, timeout=8, attempt_label=""):
    """Pre-resolve redirects and check HTTP/media health inside a visible DialogProgress."""
    heading = f"Conectando ({attempt_label})" if attempt_label else "Conectando ao servidor"
    source_desc = stremio.clean_display_text(chosen.get("label") or chosen.get("addon") or "")
    pdiag = _create_progress_dialog(
        heading,
        f"Verificando {source_desc or display_name}...",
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
                    pdiag.update(pct, f"Verificando disponibilidade ({source_desc or display_name})...")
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

            auto_enabled, pref_addon, pref_quality, pref_lang = _get_auto_select_prefs()
            force_list = params.get("force_list") in ("1", "true", "yes")
            exclude_url = (params.get("exclude_url") or "").strip()
            exclude_urls_raw = (params.get("exclude_urls") or "").strip()
            retry_count = _safe_int(params.get("retry_count"), 0)
            probe_timeout = min(8, max(5, timeout))
            chosen = None
            probe_info = None
            failed_urls = set()
            if exclude_url:
                failed_urls.add(exclude_url)
            if exclude_urls_raw:
                for u in exclude_urls_raw.split("||"):
                    if u.strip():
                        failed_urls.add(u.strip())

            if auto_enabled and not force_list:
                matched = [
                    st for st in stremio.filter_preferred_streams(
                        streams,
                        preferred_addon=pref_addon,
                        preferred_quality=pref_quality,
                        preferred_language=pref_lang,
                    )
                    if st["url"] not in failed_urls
                ]
                criteria_text = _format_auto_select_criteria(pref_addon, pref_quality, pref_lang)

                if matched:
                    total_candidates = len(matched)
                    for attempt_idx, candidate in enumerate(matched, 1):
                        res = _probe_stream_with_progress(
                            candidate,
                            display_name,
                            timeout=probe_timeout,
                            attempt_label=f"Auto {attempt_idx}/{total_candidates}",
                        )
                        if res.get("canceled"):
                            _resolve_failure()
                            return
                        if res.get("ok"):
                            chosen = candidate
                            probe_info = res
                            break
                        failed_urls.add(candidate["url"])
                        xbmc.log(
                            f"[{ADDON_ID}] auto-select candidate {attempt_idx}/{total_candidates} failed "
                            f"({res.get('error')}): {candidate['url']}",
                            xbmc.LOGWARNING,
                        )
                    if chosen is None:
                        _notify(
                            "Seleção Automática",
                            f"Fontes ({criteria_text}) falharam • Abrindo listagem...",
                            icon=xbmcgui.NOTIFICATION_WARNING,
                            ms=4500,
                        )
                else:
                    _notify(
                        "Seleção Automática",
                        f"Nenhuma fonte com ({criteria_text}) • Abrindo listagem...",
                        icon=xbmcgui.NOTIFICATION_WARNING,
                        ms=4500,
                    )
            elif len(streams) == 1:
                res = _probe_stream_with_progress(streams[0], display_name, timeout=probe_timeout)
                if res.get("canceled"):
                    _resolve_failure()
                    return
                if res.get("ok"):
                    chosen = streams[0]
                    probe_info = res
                else:
                    failed_urls.add(streams[0]["url"])
                    _notify(
                        "Fonte indisponível",
                        f"{res.get('error') or 'Servidor indisponível'} • Abrindo listagem...",
                        icon=xbmcgui.NOTIFICATION_WARNING,
                        ms=4000,
                    )

            # Manual selection (also acts as automatic fallback whenever auto-selection fails or finds no match)
            if chosen is None:
                active_addon_filter = ""
                while True:
                    picker_streams = []
                    for st in streams:
                        if st["url"] in failed_urls:
                            marked = dict(st)
                            marked["display_label"] = f"[COLOR FFEF5350][OFFLINE][/COLOR] {st.get('display_label') or st['label']}"
                            picker_streams.append(marked)
                        else:
                            picker_streams.append(st)

                    idx, active_addon_filter = _select_stream_dialog(
                        picker_streams,
                        title=display_name,
                        poster=poster,
                        fanart=fanart,
                        initial_addon=active_addon_filter,
                    )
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

                    failed_urls.add(candidate["url"])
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
            "base_url": (params.get("base_url") or "").strip(),
            "stream_url": final_url,
            "source_url": chosen["url"],
            "exclude_urls": sorted(failed_urls),
            "retry_count": retry_count,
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


def _save_stremio_session(auth_key, user=None):
    ADDON.setSetting("stremio_auth_key", (auth_key or "").strip())
    email = ((user or {}).get("email") or "").strip()
    if email:
        ADDON.setSetting("stremio_connected_account", email)


def _clear_stremio_session():
    ADDON.setSetting("stremio_auth_key", "")
    ADDON.setSetting("stremio_connected_account", "")


def _sync_addons_with_auth_key(auth_key):
    urls = stremio.stremio_get_addons(auth_key)
    ADDON.setSetting("synced_addons_json", json.dumps(urls))
    watch_history.invalidate_manifest_cache(_get_data_dir())
    try:
        _setup_wizard().refresh_nimbus_widgets(reload_skin=True)
    except Exception:
        pass
    _notify("Stremio Bridge", f"{len(urls)} addon(s) sincronizado(s) na Home!")
    xbmc.executebuiltin("Container.Refresh")


def action_link_stremio():
    from resources.lib import link_dialog

    try:
        auth = link_dialog.prompt_link_code_auth(
            ADDON.getAddonInfo("path"),
            stremio.stremio_create_link_code,
            stremio.stremio_read_link_code,
        )
    except Exception as exc:
        _notify("Stremio Bridge", f"Erro no pareamento: {exc}", xbmcgui.NOTIFICATION_ERROR)
        return

    if not auth or not auth.get("authKey"):
        _notify("Stremio Bridge", "Pareamento cancelado ou expirado.")
        return

    auth_key = auth["authKey"]
    user = auth.get("user") or {}
    if not user.get("email"):
        try:
            user = stremio.stremio_get_user(auth_key)
        except Exception:
            pass
    _save_stremio_session(auth_key, user)
    try:
        _sync_addons_with_auth_key(auth_key)
    except Exception as exc:
        _notify("Stremio Bridge", f"Erro ao sincronizar: {exc}", xbmcgui.NOTIFICATION_ERROR)


def action_set_stremio_authkey():
    dlg = xbmcgui.Dialog()
    current_key = (ADDON.getSetting("stremio_auth_key") or "").strip()
    auth_key = (dlg.input("AuthKey da conta Stremio (web.stremio.com)", defaultt=current_key) or "").strip()
    if not auth_key:
        return
    user = {}
    try:
        user = stremio.stremio_get_user(auth_key)
    except Exception:
        pass
    try:
        _sync_addons_with_auth_key(auth_key)
        _save_stremio_session(auth_key, user)
    except Exception as exc:
        _notify("Stremio Bridge", f"AuthKey inválida ou erro ao sincronizar: {exc}", xbmcgui.NOTIFICATION_ERROR)


def action_disconnect_stremio():
    _clear_stremio_session()
    _notify("Stremio Bridge", "Conta Stremio desconectada.")
    xbmc.executebuiltin("Container.Refresh")


def action_web_config():
    from resources.lib import web_config

    status_hook = {"fn": None}

    def _set_status(msg):
        fn = status_hook.get("fn")
        if fn:
            try:
                fn(msg)
            except Exception:
                pass

    def _get_state():
        state = {k: (ADDON.getSetting(k) or "") for k in web_config.EDITABLE_SETTINGS}
        state["auth_key"] = (ADDON.getSetting("stremio_auth_key") or "").strip()
        state["connected_account"] = (ADDON.getSetting("stremio_connected_account") or "").strip()
        try:
            state["synced_addons"] = json.loads(ADDON.getSetting("synced_addons_json") or "[]")
        except Exception:
            state["synced_addons"] = []
        return state

    def _save_settings(payload):
        for key in web_config.EDITABLE_SETTINGS:
            if key not in payload:
                continue
            val = payload[key]
            if key in web_config.BOOL_SETTINGS:
                norm = "true" if str(val).lower() in ("true", "1", "yes", "on") else "false"
            elif key in web_config.INT_SETTINGS:
                lo, hi, default = web_config.INT_SETTINGS[key]
                parsed = _safe_int(val, default)
                if parsed is None:
                    parsed = default
                norm = str(max(lo, min(hi, parsed)))
            else:
                norm = str(val or "").strip()
            ADDON.setSetting(key, norm)
        watch_history.invalidate_manifest_cache(_get_data_dir())
        _set_status("Configurações salvas pelo celular!")
        return "Configurações salvas no Kodi!"

    def _sync_now():
        auth_key = (ADDON.getSetting("stremio_auth_key") or "").strip()
        if not auth_key:
            raise RuntimeError("Conecte sua conta Stremio primeiro.")
        urls = stremio.stremio_get_addons(auth_key)
        ADDON.setSetting("synced_addons_json", json.dumps(urls))
        watch_history.invalidate_manifest_cache(_get_data_dir())
        _set_status(f"{len(urls)} addon(s) sincronizado(s) pelo celular!")
        return f"{len(urls)} addon(s) sincronizado(s)!"

    def _set_authkey(key):
        clean = (key or "").strip()
        if not clean:
            raise ValueError("AuthKey vazia")
        user = {}
        try:
            user = stremio.stremio_get_user(clean)
        except Exception:
            pass
        urls = stremio.stremio_get_addons(clean)
        ADDON.setSetting("synced_addons_json", json.dumps(urls))
        _save_stremio_session(clean, user)
        watch_history.invalidate_manifest_cache(_get_data_dir())
        _set_status(f"Conta conectada! {len(urls)} addon(s) sincronizado(s).")
        return f"Conta conectada! {len(urls)} addon(s) sincronizado(s)."

    def _disconnect():
        _clear_stremio_session()
        _set_status("Conta Stremio desconectada pelo celular.")

    def _link_poll(code):
        auth = stremio.stremio_read_link_code(code)
        if not auth or not auth.get("authKey"):
            return {"authorized": False}
        auth_key = auth["authKey"]
        user = auth.get("user") or {}
        if not user.get("email"):
            try:
                user = stremio.stremio_get_user(auth_key)
            except Exception:
                pass
        urls = stremio.stremio_get_addons(auth_key)
        ADDON.setSetting("synced_addons_json", json.dumps(urls))
        _save_stremio_session(auth_key, user)
        watch_history.invalidate_manifest_cache(_get_data_dir())
        _set_status(f"Conta autorizada! {len(urls)} addon(s) sincronizado(s).")
        return {"authorized": True, "message": f"Conectado! {len(urls)} addon(s) sincronizado(s)."}

    callbacks = {
        "get_state": _get_state,
        "save_settings": _save_settings,
        "sync_now": _sync_now,
        "set_authkey": _set_authkey,
        "disconnect": _disconnect,
        "link_start": stremio.stremio_create_link_code,
        "link_poll": _link_poll,
        "set_status_hook": lambda fn: status_hook.__setitem__("fn", fn),
    }

    web_config.prompt_web_config(ADDON.getAddonInfo("path"), callbacks)
    watch_history.invalidate_manifest_cache(_get_data_dir())
    try:
        _setup_wizard().refresh_nimbus_widgets(reload_skin=True)
    except Exception:
        pass
    xbmc.executebuiltin("Container.Refresh")


def _prompt_email_password_sync():
    email = (ADDON.getSetting("stremio_email") or "").strip()
    password = ADDON.getSetting("stremio_password") or ""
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
    try:
        auth_key, user = stremio.stremio_login(email, password)
        _save_stremio_session(auth_key, user or {"email": email})
        _sync_addons_with_auth_key(auth_key)
    except Exception as exc:
        _notify("Stremio Bridge", f"Erro ao sincronizar: {exc}", xbmcgui.NOTIFICATION_ERROR)


def action_sync_stremio(prompt_if_empty=False):
    auth_key = (ADDON.getSetting("stremio_auth_key") or "").strip()
    connected = (ADDON.getSetting("stremio_connected_account") or "").strip()

    if prompt_if_empty:
        dlg = xbmcgui.Dialog()
        if auth_key:
            title = f"Conta Stremio ({connected or 'Conectada'})"
            choice = dlg.select(
                title,
                [
                    "Sincronizar addons agora",
                    "Conectar outra conta (Código / QR Code)",
                    "Desconectar conta",
                ],
            )
            if choice == 0:
                pass
            elif choice == 1:
                action_link_stremio()
                return
            elif choice == 2:
                action_disconnect_stremio()
                return
            else:
                return
        else:
            choice = dlg.select(
                "Conectar Conta Stremio",
                [
                    "Código / QR Code (Facebook, Google, E-mail) — Recomendado",
                    "E-mail e Senha do Stremio",
                    "Colar AuthKey manualmente",
                ],
            )
            if choice == 0:
                action_link_stremio()
            elif choice == 1:
                _prompt_email_password_sync()
            elif choice == 2:
                action_set_stremio_authkey()
            return

    if auth_key:
        try:
            _sync_addons_with_auth_key(auth_key)
            return
        except Exception as exc:
            _clear_stremio_session()
            _notify("Stremio Bridge", f"Sessão expirada ({exc}). Reconecte sua conta.", xbmcgui.NOTIFICATION_WARNING)
            return

    email = (ADDON.getSetting("stremio_email") or "").strip()
    password = ADDON.getSetting("stremio_password") or ""
    if not email or not password:
        _notify("Stremio Bridge", "Conecte via Código/QR Code ou informe e-mail e senha primeiro", xbmcgui.NOTIFICATION_WARNING)
        return
    try:
        auth_key, user = stremio.stremio_login(email, password)
        _save_stremio_session(auth_key, user or {"email": email})
        _sync_addons_with_auth_key(auth_key)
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
    elif action == "auto_select_menu":
        action_auto_select_menu()
    elif action == "pick_pref_addon":
        action_pick_pref_addon()
    elif action == "pick_pref_quality":
        action_pick_pref_quality()
    elif action == "pick_pref_language":
        action_pick_pref_language()
    elif action == "reset_auto_prefs":
        action_reset_auto_prefs()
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
    elif action == "season":
        action_season(params)
    elif action == "play":
        action_play(params)
    elif action == "sync_stremio":
        action_sync_stremio(prompt_if_empty=False)
    elif action == "sync_stremio_prompt":
        action_sync_stremio(prompt_if_empty=True)
    elif action == "link_stremio":
        action_link_stremio()
    elif action == "set_stremio_authkey":
        action_set_stremio_authkey()
    elif action == "disconnect_stremio":
        action_disconnect_stremio()
    elif action == "web_config":
        action_web_config()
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
