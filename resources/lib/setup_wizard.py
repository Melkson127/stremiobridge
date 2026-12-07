# -*- coding: utf-8 -*-
"""Automatic installer and configurator for Nimbus skin, TMDb Helper (pt-BR), dynamic Stremio widgets, and YouTube trailers."""

from html import escape
import gzip
import io
import json
import os
import platform
import re
import sqlite3
import ssl
import sys
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET
import zipfile

from resources.lib import stremio, watch_history

KODI_OMEGA_REPO_BASE = "https://mirrors.kodi.tv/addons/omega"
KODI_OMEGA_INDEX_URL = f"{KODI_OMEGA_REPO_BASE}/addons.xml.gz"

IVARBRANDT_PACKAGES = {
    "repository.ivarbrandt": "https://ivarbrandt.github.io/repository.ivarbrandt-1.0.3.zip",
    "script.nimbus.helper": "https://ivarbrandt.github.io/packages/script.nimbus.helper/script.nimbus.helper-0.0.52.zip",
    "skin.nimbus": "https://ivarbrandt.github.io/packages/skin.nimbus/skin.nimbus-0.1.43.zip",
}

YOUTUBE_FALLBACK_URL = f"{KODI_OMEGA_REPO_BASE}/plugin.video.youtube/plugin.video.youtube-7.4.4.zip"
INPUTSTREAM_ADAPTIVE_VERSION_FALLBACK = "21.5.25"

DEFAULT_TRAILER_DELAY_SECS = 1
MAX_ADDON_HOME_WIDGETS = 4

_UNUSED_HOME_MENU_SETTINGS = (
    "homemenunomusicbutton",
    "homemenunomusicvideobutton",
    "homemenunotvbutton",
    "homemenunoradiobutton",
    "homemenunopicturesbutton",
    "homemenunoweatherbutton",
    "homemenunogamesbutton",
    "homemenunovideosbutton",
    "homemenunofavbutton",
    "homemenunocustom3button",
)

TMDB_PLAYER_JSON = {
    "name": "Stremio Bridge",
    "plugin": "plugin.video.stremiobridge",
    "priority": 100,
    "is_resolvable": "true",
    "assert": {
        "play_movie": ["imdb"],
        "play_episode": ["imdb", "season", "episode"],
    },
    "play_movie": "plugin://plugin.video.stremiobridge/?action=play&type=movie&imdb={imdb}&title={title_url}&year={year}&poster={poster_url}&fanart={fanart_url}",
    "play_episode": "plugin://plugin.video.stremiobridge/?action=play&type=series&imdb={imdb}&season={season}&episode={episode}&title={title_url}&showname={showname_url}&year={year}&poster={poster_url}&fanart={fanart_url}",
}

# Lightweight base layout:
# - Tab 1 (19000 / movie): Unified "Home" with Continue Watching + Top Movies/Series + Dynamic Stremio Addon Catalogs
# - Tab 2 (22000 / tvshow): "Filmes" (lean 3-widget movie view)
# - Tab 3 (23000 / custom1): "Séries" (lean 3-widget series view)
# - Tab 4 (24000 / custom2): "Continuar Assistindo" (instant local history, zero network load)
BASE_NIMBUS_CPATHS = [
    # Main Menus
    (
        "movie.main_menu",
        "plugin://plugin.video.themoviedb.helper/?info=trending_day&tmdb_type=movie",
        "Home",
        "",
        "",
    ),
    (
        "tvshow.main_menu",
        "plugin://plugin.video.themoviedb.helper/?info=popular&tmdb_type=movie",
        "Filmes",
        "",
        "",
    ),
    (
        "custom1.main_menu",
        "plugin://plugin.video.themoviedb.helper/?info=trending_day&tmdb_type=tv",
        "Séries",
        "",
        "",
    ),
    (
        "custom2.main_menu",
        "plugin://plugin.video.stremiobridge/?action=continue_watching",
        "Continuar Assistindo",
        "",
        "",
    ),
    # Tab 1: Unified Home Widgets (movie.widget.1..5 + dynamic Stremio addon catalogs starting at 6)
    (
        "movie.widget.1",
        "plugin://plugin.video.stremiobridge/?action=continue_watching",
        "Continuar Assistindo",
        "WidgetListPoster",
        "Continuar Assistindo | Poster",
    ),
    (
        "movie.widget.2",
        "plugin://plugin.video.themoviedb.helper/?info=trending_day&tmdb_type=movie",
        "Filmes em Alta",
        "WidgetListPoster",
        "Filmes em Alta | Poster",
    ),
    (
        "movie.widget.3",
        "plugin://plugin.video.themoviedb.helper/?info=trending_day&tmdb_type=tv",
        "Séries em Alta",
        "WidgetListPoster",
        "Séries em Alta | Poster",
    ),
    (
        "movie.widget.4",
        "plugin://plugin.video.themoviedb.helper/?info=now_playing&tmdb_type=movie",
        "Lançamentos nos Cinemas",
        "WidgetListPoster",
        "Lançamentos nos Cinemas | Poster",
    ),
    (
        "movie.widget.5",
        "plugin://plugin.video.themoviedb.helper/?info=popular&tmdb_type=tv",
        "Séries Populares",
        "WidgetListPoster",
        "Séries Populares | Poster",
    ),
    # Tab 2: Filmes (tvshow.widget.1..3)
    (
        "tvshow.widget.1",
        "plugin://plugin.video.themoviedb.helper/?info=popular&tmdb_type=movie",
        "Filmes Populares",
        "WidgetListPoster",
        "Filmes Populares | Poster",
    ),
    (
        "tvshow.widget.2",
        "plugin://plugin.video.themoviedb.helper/?info=top_rated&tmdb_type=movie",
        "Mais Bem Avaliados",
        "WidgetListPoster",
        "Mais Bem Avaliados | Poster",
    ),
    (
        "tvshow.widget.3",
        "plugin://plugin.video.themoviedb.helper/?info=discover&tmdb_type=movie&with_genres=28&with_id=True&sort_by=popularity.desc",
        "Ação e Aventura",
        "WidgetListPoster",
        "Ação e Aventura | Poster",
    ),
    # Tab 3: Séries (custom1.widget.1..3)
    (
        "custom1.widget.1",
        "plugin://plugin.video.themoviedb.helper/?info=on_the_air&tmdb_type=tv",
        "No Ar (Novos Episódios)",
        "WidgetListPoster",
        "No Ar (Novos Episódios) | Poster",
    ),
    (
        "custom1.widget.2",
        "plugin://plugin.video.themoviedb.helper/?info=top_rated&tmdb_type=tv",
        "Mais Bem Avaliadas",
        "WidgetListPoster",
        "Mais Bem Avaliadas | Poster",
    ),
    (
        "custom1.widget.3",
        "plugin://plugin.video.themoviedb.helper/?info=discover&tmdb_type=tv&with_genres=16&with_id=True&sort_by=popularity.desc",
        "Animes Populares",
        "WidgetListPoster",
        "Animes Populares | Poster",
    ),
    # Tab 4: Continuar Assistindo (custom2.widget.1)
    (
        "custom2.widget.1",
        "plugin://plugin.video.stremiobridge/?action=continue_watching",
        "Continuar Assistindo",
        "WidgetListPoster",
        "Continuar Assistindo | Poster",
    ),
]

# Backwards-compatible alias for unit tests and callers
NIMBUS_CPATHS = BASE_NIMBUS_CPATHS


def _read_configured_addon_urls(userdata_dir):
    """Read Stremio manifest URLs from plugin.video.stremiobridge/settings.xml."""
    settings_path = os.path.join(userdata_dir, "addon_data", "plugin.video.stremiobridge", "settings.xml")
    if not os.path.isfile(settings_path):
        return []
    urls = []
    seen = set()
    try:
        tree = ET.parse(settings_path)
        root = tree.getroot()
    except Exception:
        return []

    values = {}
    for el in root.findall("setting"):
        sid = el.attrib.get("id", "")
        text = (el.text or "").strip()
        if not text and "value" in el.attrib:
            text = (el.attrib.get("value") or "").strip()
        values[sid] = text

    for idx in range(1, 7):
        norm = stremio.manifest_url_for(values.get(f"addon_url_{idx}", ""))
        if norm and norm not in seen:
            seen.add(norm)
            urls.append(norm)

    raw_synced = values.get("synced_addons_json", "")
    if raw_synced:
        try:
            for item in json.loads(raw_synced):
                norm = stremio.manifest_url_for(item)
                if norm and norm not in seen:
                    seen.add(norm)
                    urls.append(norm)
        except Exception:
            pass
    return urls


def discover_addon_catalog_widgets(userdata_dir, max_catalogs=MAX_ADDON_HOME_WIDGETS, fetch_fn=None):
    """Return a list of (header, plugin_path) tuples for browseable catalogs from configured Stremio addons."""
    urls = _read_configured_addon_urls(userdata_dir)
    if not urls:
        return []

    data_dir = os.path.join(userdata_dir, "addon_data", "plugin.video.stremiobridge")
    loader = fetch_fn or stremio.fetch_manifest
    widgets = []
    seen_keys = set()

    for url in urls:
        if len(widgets) >= max_catalogs:
            break
        manifest = watch_history.get_cached_manifest(data_dir, url)
        if not manifest:
            try:
                manifest = loader(url, timeout=8)
                watch_history.save_cached_manifest(data_dir, url, manifest)
            except Exception:
                continue
        base_url = manifest.get("_base_url") or stremio.normalize_base_url(url)
        addon_name = stremio.clean_display_text(manifest.get("name") or base_url)
        logo = (manifest.get("logo") or "").strip()
        bg = (manifest.get("background") or "").strip()

        for cat in manifest.get("catalogs") or []:
            if len(widgets) >= max_catalogs:
                break
            c_type = (cat.get("type") or "").strip()
            c_id = (cat.get("id") or "").strip()
            if not c_type or not c_id:
                continue
            # Skip search-only / required-extra catalogs that cannot be browsed as a Home widget
            extras = cat.get("extra") or []
            if any(isinstance(e, dict) and e.get("isRequired") for e in extras):
                continue

            dedup_key = (base_url, c_type, c_id)
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)

            cat_name = stremio.clean_display_text(cat.get("name") or c_id)
            header = f"{addon_name} • {cat_name}" if addon_name and addon_name.lower() not in cat_name.lower() else cat_name
            qs = urlencode({
                k: v for k, v in (
                    ("action", "catalog"),
                    ("base_url", base_url),
                    ("type", c_type),
                    ("id", c_id),
                    ("logo", logo),
                    ("bg", bg),
                )
                if v
            })
            plugin_path = f"plugin://plugin.video.stremiobridge/?{qs}"
            widgets.append((header, plugin_path))

    return widgets


def build_nimbus_cpaths(userdata_dir=None, addon_catalog_widgets=None):
    """Build complete Nimbus cpath rows, combining base menus/widgets with configured Stremio addon catalogs."""
    rows = list(BASE_NIMBUS_CPATHS)
    if addon_catalog_widgets is None and userdata_dir:
        addon_catalog_widgets = discover_addon_catalog_widgets(userdata_dir)

    next_home_idx = 6
    for header, plugin_path in (addon_catalog_widgets or [])[:MAX_ADDON_HOME_WIDGETS]:
        rows.append((
            f"movie.widget.{next_home_idx}",
            plugin_path,
            header,
            "WidgetListPoster",
            f"{header} | Poster",
        ))
        next_home_idx += 1
    return rows


def _render_main_menu_xml(include_name, header, path, menu_id, prop_id, visible_setting):
    esc_path = escape(path, quote=False)
    esc_header = escape(header, quote=False)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<includes>\n"
        f'  <include name="{include_name}">\n'
        "    <item>\n"
        f"      <label>{esc_header}</label>\n"
        f"      <onclick>ActivateWindow(Videos,{esc_path},return)</onclick>\n"
        f'      <property name="menu_id">$NUMBER[{menu_id}]</property>\n'
        f'      <property name="id">{prop_id}</property>\n'
        f"      <visible>!Skin.HasSetting({visible_setting})</visible>\n"
        "    </item>\n"
        "  </include>\n"
        "</includes>\n"
    )


def _render_widgets_xml(include_name, base_list_id, prefix, cpaths):
    entries = []
    for cpath_setting, cpath_path, cpath_header, cpath_type, _ in cpaths:
        if cpath_setting.startswith(f"{prefix}."):
            idx = int(cpath_setting.split(".")[-1])
            entries.append((idx, cpath_path, cpath_header, cpath_type))
    entries.sort(key=lambda item: item[0])

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        "<includes>",
        f'  <include name="{include_name}">',
    ]
    for idx, cpath_path, cpath_header, cpath_type in entries:
        esc_path = escape(cpath_path, quote=True)
        esc_header = escape(cpath_header, quote=True)
        lines.extend([
            f'    <include content="{cpath_type}">',
            f'      <param name="content_path" value="{esc_path}"/>',
            f'      <param name="widget_header" value="{esc_header}"/>',
            '      <param name="widget_target" value="videos"/>',
            f'      <param name="list_id" value="{base_list_id + idx}"/>',
            "    </include>",
        ])
    lines.extend(["  </include>", "</includes>", ""])
    return "\n".join(lines)


def _build_nimbus_xml_files(cpaths=None):
    rows = cpaths or BASE_NIMBUS_CPATHS
    by_key = {row[0]: row for row in rows}
    return {
        "script-nimbus-main_menu_movies.xml": _render_main_menu_xml(
            "MoviesMainMenu",
            by_key["movie.main_menu"][2],
            by_key["movie.main_menu"][1],
            19000,
            "movies",
            "HomeMenuNoMoviesButton",
        ),
        "script-nimbus-main_menu_tvshows.xml": _render_main_menu_xml(
            "TVShowsMainMenu",
            by_key["tvshow.main_menu"][2],
            by_key["tvshow.main_menu"][1],
            22000,
            "tvshows",
            "HomeMenuNoTVShowsButton",
        ),
        "script-nimbus-main_menu_custom1.xml": _render_main_menu_xml(
            "Custom1MainMenu",
            by_key["custom1.main_menu"][2],
            by_key["custom1.main_menu"][1],
            23000,
            "custom1",
            "HomeMenuNoCustom1Button",
        ),
        "script-nimbus-main_menu_custom2.xml": _render_main_menu_xml(
            "Custom2MainMenu",
            by_key["custom2.main_menu"][2],
            by_key["custom2.main_menu"][1],
            24000,
            "custom2",
            "HomeMenuNoCustom2Button",
        ),
        "script-nimbus-widget_movies.xml": _render_widgets_xml("MovieWidgets", 19010, "movie.widget", rows),
        "script-nimbus-widget_tvshows.xml": _render_widgets_xml("TVShowWidgets", 22010, "tvshow.widget", rows),
        "script-nimbus-widget_custom1.xml": _render_widgets_xml("Custom1Widgets", 23010, "custom1.widget", rows),
        "script-nimbus-widget_custom2.xml": _render_widgets_xml("Custom2Widgets", 24010, "custom2.widget", rows),
    }


def patch_nimbus_trailer_timer(addons_dir):
    """Patch Nimbus's autoplay_trailer_timer and TrailerControl includes so:
    1. TV series from TMDb Helper (which lack ListItem.IMDBNumber) ALSO play trailers.
    2. Timers.xml triggers async direct-HTTPS resolution via service.py (SetProperty(stremiobridge.trailer_req,...))
       instead of blocking Kodi's UI thread for 1.7-2.5s inside PlayMedia(plugin://plugin.video.youtube/...).
    3. Zero local HTTP server / zero InputStream Adaptive / zero HTTP 403 / zero navigation freeze.
    4. HomeTrailerControl always starts autoplay_trailer_timer on card switch and clears pending requests on unfocus.
    """
    timers_path = os.path.join(addons_dir, "skin.nimbus", "xml", "Timers.xml")
    if not os.path.isfile(timers_path):
        return False

    with open(timers_path, "r", encoding="utf-8", errors="replace") as fh:
        xml_text = fh.read()

    cond = (
        "!String.IsEmpty(ListItem.Trailer) + !Player.HasMedia + "
        "!Window.IsVisible(DialogSelect.xml) + !Window.IsVisible(DialogConfirm.xml) + "
        "!Window.IsVisible(StreamPicker.xml) + "
        "[ControlGroup(2000).HasFocus | Control.HasFocus(50) | Control.HasFocus(51) | "
        "Control.HasFocus(54) | Control.HasFocus(55) | Control.HasFocus(56)]"
    )
    new_block = (
        "    <timer>\n"
        "        <name>autoplay_trailer_timer</name>\n"
        "        <description>Timer to autoplay trailers (async direct HTTPS, zero UI freeze)</description>\n"
        "        <start reset=\"true\">Control.HasFocus($PARAM[list_id])</start>\n"
        "        <stop>Integer.IsGreaterOrEqual(Skin.TimerElapsedSecs(autoplay_trailer_timer),Skin.Numeric(TrailerDelaySecs))</stop>\n"
        f"        <onstop condition=\"{cond}\">SetProperty(stremiobridge.trailer_req,$INFO[ListItem.Trailer],Home)</onstop>\n"
        "    </timer>"
    )

    timer_re = re.compile(
        r"\s*<timer>\s*<name>autoplay_trailer_timer</name>.*?</timer>",
        re.DOTALL,
    )
    if not timer_re.search(xml_text):
        return False

    patched = timer_re.sub("\n" + new_block, xml_text, count=1)
    if patched != xml_text:
        with open(timers_path, "w", encoding="utf-8") as fh:
            fh.write(patched)

    # Also patch HomeTrailerControl & VideoTrailerControl in Includes.xml so:
    # - switching directly from a playing trailer card still starts autoplay_trailer_timer
    # - onunfocus clears any pending async trailer request immediately
    includes_path = os.path.join(addons_dir, "skin.nimbus", "xml", "Includes.xml")
    if os.path.isfile(includes_path):
        with open(includes_path, "r", encoding="utf-8", errors="replace") as fh:
            inc_text = fh.read()
        new_inc = inc_text
        old_focus = (
            '<onfocus condition="!Player.HasMedia + String.IsEqual(Skin.String(trailerSetting),2) '
            '+ String.IsEmpty(Skin.String(TrailerPlaying))">Skin.TimerStart(autoplay_trailer_timer)</onfocus>'
        )
        new_focus = (
            '<onfocus condition="String.IsEqual(Skin.String(trailerSetting),2)">'
            'Skin.TimerStart(autoplay_trailer_timer)</onfocus>'
        )
        if old_focus in new_inc:
            new_inc = new_inc.replace(old_focus, new_focus, 1)

        clear_tag = '<onunfocus>ClearProperty(stremiobridge.trailer_req,Home)</onunfocus>'
        if clear_tag not in new_inc:
            new_inc = new_inc.replace(
                '<onunfocus condition="!String.IsEmpty(Skin.String(TrailerPlaying))">Skin.Reset(TrailerPlaying)</onunfocus>',
                '<onunfocus condition="!String.IsEmpty(Skin.String(TrailerPlaying))">Skin.Reset(TrailerPlaying)</onunfocus>\n\t\t\t' + clear_tag,
            )
        if new_inc != inc_text:
            with open(includes_path, "w", encoding="utf-8") as fh:
                fh.write(new_inc)
    return True


def patch_nimbus_performance(addons_dir):
    """Optimize Nimbus skin animations for smooth 60fps navigation on modest GPUs.

    1. Disables the infinite 60fps GlowPulse loop (lets Kodi's dirty-region renderer idle cleanly).
    2. Speeds up vertical widget slide animations from 500ms to 220ms for snappier scrolling.
    """
    anim_path = os.path.join(addons_dir, "skin.nimbus", "xml", "Includes_Animations.xml")
    if not os.path.isfile(anim_path):
        return False

    with open(anim_path, "r", encoding="utf-8", errors="replace") as fh:
        xml_text = fh.read()

    patched = xml_text
    # Disable continuous GlowPulse loop that prevents GPU dirty-region sleep
    glow_re = re.compile(
        r'(<include name="GlowPulse">\s*<animation type="Conditional" condition=")true(" pulse="true">)',
        re.DOTALL,
    )
    patched = glow_re.sub(r'\1false\2', patched)

    # Make widget vertical scrolling crisp (220ms instead of sluggish 500ms)
    patched = patched.replace(
        'effect="slide" end="0,-184" time="500"',
        'effect="slide" end="0,-184" time="220"',
    )

    if patched != xml_text:
        with open(anim_path, "w", encoding="utf-8") as fh:
            fh.write(patched)
    return True


def configure_kodi_performance(userdata_dir):
    """Write lightweight GPU/dirty-region advancedsettings.xml and tune Kodi 21 network file cache."""
    adv_path = os.path.join(userdata_dir, "advancedsettings.xml")
    desired_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<advancedsettings>\n"
        "    <imageres>540</imageres>\n"
        "    <fanartres>720</fanartres>\n"
        "    <bginfoloadermaxthreads>2</bginfoloadermaxthreads>\n"
        "    <gui>\n"
        "        <algorithmdirtyregions>3</algorithmdirtyregions>\n"
        "        <nofliptimeout>0</nofliptimeout>\n"
        "    </gui>\n"
        "</advancedsettings>\n"
    )
    # Only write if missing or managed by Stremio Bridge (preserve custom user advancedsettings)
    should_write = not os.path.isfile(adv_path)
    if not should_write:
        try:
            existing = open(adv_path, "r", encoding="utf-8", errors="replace").read()
            if "algorithmdirtyregions" not in existing and len(existing.strip()) < 100:
                should_write = True
        except Exception:
            should_write = False
    if should_write:
        os.makedirs(userdata_dir, exist_ok=True)
        with open(adv_path, "w", encoding="utf-8") as fh:
            fh.write(desired_xml)

    # Tune Kodi 21 built-in network cache via JSON-RPC when running inside Kodi
    try:
        _jsonrpc("Settings.SetSettingValue", {"setting": "filecache.buffermode", "value": 1})
        _jsonrpc("Settings.SetSettingValue", {"setting": "filecache.memorysize", "value": 64})
        _jsonrpc("Settings.SetSettingValue", {"setting": "filecache.chunksize", "value": 262144})
        _jsonrpc("Settings.SetSettingValue", {"setting": "filecache.readfactor", "value": 400})
    except Exception:
        pass
    return adv_path


def _build_ssl_context():
    """Prefer Kodi's bundled CA certificate store when available."""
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


def _download_and_extract(url, dest_dir, timeout=30):
    req = Request(url, headers={"User-Agent": "StremioBridge/1.4 (Kodi)"})
    ctx = _build_ssl_context()
    with urlopen(req, timeout=timeout, context=ctx) as resp:
        data = resp.read()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        zf.extractall(dest_dir)


def _detect_kodi_binary_platform():
    """Return the Kodi Omega binary repo platform suffix (e.g. windows-x86_64) or None."""
    try:
        import xbmc
        if xbmc.getCondVisibility("System.Platform.Android"):
            arch = (platform.machine() or "").lower()
            return "android-aarch64" if ("64" in arch or "aarch64" in arch) else "android-armv7"
    except Exception:
        pass

    arch = (platform.machine() or "").lower()
    is_64 = ("64" in arch) or (sys.maxsize > 2**32)
    if sys.platform.startswith("win"):
        return "windows-x86_64" if is_64 else "windows-i686"
    if sys.platform == "darwin":
        return "osx-arm64" if ("arm" in arch or "aarch64" in arch) else "osx-x86_64"
    return None


def _resolve_kodi_repo_packages(timeout=30):
    """Fetch official Kodi Omega addons.xml.gz and return download URLs for YouTube + InputStream Adaptive."""
    plat = _detect_kodi_binary_platform()
    urls = {}
    try:
        req = Request(KODI_OMEGA_INDEX_URL, headers={"User-Agent": "Kodi/21.3"})
        ctx = _build_ssl_context()
        with urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = gzip.decompress(resp.read())
        root = ET.fromstring(raw)
        for addon_el in root.findall("addon"):
            aid = addon_el.attrib.get("id")
            path_el = addon_el.find(".//path")
            rel_path = (path_el.text or "").strip() if path_el is not None else ""
            if not rel_path:
                continue
            if aid == "plugin.video.youtube":
                urls["plugin.video.youtube"] = f"{KODI_OMEGA_REPO_BASE}/{rel_path.lstrip('/')}"
            elif aid == "inputstream.adaptive" and plat and f"+{plat}/" in rel_path:
                urls["inputstream.adaptive"] = f"{KODI_OMEGA_REPO_BASE}/{rel_path.lstrip('/')}"
    except Exception:
        pass

    if "plugin.video.youtube" not in urls:
        urls["plugin.video.youtube"] = YOUTUBE_FALLBACK_URL
    if plat and "inputstream.adaptive" not in urls:
        urls["inputstream.adaptive"] = (
            f"{KODI_OMEGA_REPO_BASE}/inputstream.adaptive+{plat}/"
            f"inputstream.adaptive-{INPUTSTREAM_ADAPTIVE_VERSION_FALLBACK}.zip"
        )
    return urls


def _upsert_xml_setting(xml_text, setting_id, value, setting_type=None):
    """Replace or insert a <setting id="...">value</setting> element."""
    type_attr = f' type="{setting_type}"' if setting_type else ""
    new_tag = f'    <setting id="{setting_id}"{type_attr}>{value}</setting>'
    pattern = re.compile(
        rf'^\s*<setting\s+id="{re.escape(setting_id)}"(?:\s+[^>]*)?(?:/>|>.*?</setting>)',
        re.MULTILINE,
    )
    if pattern.search(xml_text):
        return pattern.sub(new_tag, xml_text, count=1)
    if "</settings>" in xml_text:
        return xml_text.replace("</settings>", f"{new_tag}\n</settings>", 1)
    return f"<settings>\n{new_tag}\n</settings>\n"


def ensure_nimbus_installed(addons_dir, download_fn=_download_and_extract):
    """Ensure repository.ivarbrandt, script.nimbus.helper, and skin.nimbus exist in addons_dir."""
    installed = []
    os.makedirs(addons_dir, exist_ok=True)
    for addon_id, url in IVARBRANDT_PACKAGES.items():
        target = os.path.join(addons_dir, addon_id)
        if not os.path.isdir(target):
            download_fn(url, addons_dir)
            installed.append(addon_id)
    return installed


def ensure_youtube_installed(addons_dir, download_fn=_download_and_extract, resolve_fn=_resolve_kodi_repo_packages):
    """Ensure inputstream.adaptive (when applicable) and plugin.video.youtube exist in addons_dir."""
    installed = []
    os.makedirs(addons_dir, exist_ok=True)
    need_ia = not os.path.isdir(os.path.join(addons_dir, "inputstream.adaptive"))
    need_yt = not os.path.isdir(os.path.join(addons_dir, "plugin.video.youtube"))
    if not need_ia and not need_yt:
        return installed

    pkg_urls = resolve_fn()
    for addon_id in ("inputstream.adaptive", "plugin.video.youtube"):
        url = pkg_urls.get(addon_id)
        target = os.path.join(addons_dir, addon_id)
        if url and not os.path.isdir(target):
            download_fn(url, addons_dir)
            installed.append(addon_id)
    return installed


def configure_youtube(userdata_dir):
    """Pre-configure plugin.video.youtube for fast 720p H.264/AAC pt-BR trailer playback."""
    yt_data_dir = os.path.join(userdata_dir, "addon_data", "plugin.video.youtube")
    os.makedirs(yt_data_dir, exist_ok=True)
    settings_path = os.path.join(yt_data_dir, "settings.xml")

    if os.path.isfile(settings_path):
        with open(settings_path, "r", encoding="utf-8", errors="replace") as fh:
            xml_text = fh.read()
    else:
        xml_text = '<settings version="2">\n</settings>\n'

    xml_text = _upsert_xml_setting(xml_text, "kodion.setup_wizard", "false")
    xml_text = _upsert_xml_setting(xml_text, "kodion.setup_wizard.forced_runs", "2000000000")
    xml_text = _upsert_xml_setting(xml_text, "youtube.language", "pt")
    xml_text = _upsert_xml_setting(xml_text, "youtube.region", "BR")
    # Fast, zero-403 trailer playback via InputStream Adaptive HLS (no DASH stream_proxy 403s, no 19s FFmpeg HLS probe freeze):
    xml_text = _upsert_xml_setting(xml_text, "kodion.video.quality.ask", "false")
    xml_text = _upsert_xml_setting(xml_text, "kodion.video.quality.isa", "true")
    xml_text = _upsert_xml_setting(xml_text, "kodion.mpd.videos", "false")
    xml_text = _upsert_xml_setting(xml_text, "kodion.video.stream.select", "1")
    xml_text = _upsert_xml_setting(xml_text, "kodion.video.quality", "3")
    xml_text = _upsert_xml_setting(xml_text, "youtube.http.stream_redirect", "false")
    xml_text = _upsert_xml_setting(xml_text, "kodion.debug.log.level", "4")

    with open(settings_path, "w", encoding="utf-8") as fh:
        fh.write(xml_text)
    return settings_path


def configure_tmdb_helper(userdata_dir):
    """Write stremiobridge.json player and set TMDb Helper language to pt-BR."""
    tmdb_data_dir = os.path.join(userdata_dir, "addon_data", "plugin.video.themoviedb.helper")
    players_dir = os.path.join(tmdb_data_dir, "players")
    os.makedirs(players_dir, exist_ok=True)

    player_path = os.path.join(players_dir, "stremiobridge.json")
    with open(player_path, "w", encoding="utf-8") as fh:
        json.dump(TMDB_PLAYER_JSON, fh, indent=4, ensure_ascii=False)

    settings_path = os.path.join(tmdb_data_dir, "settings.xml")
    if os.path.isfile(settings_path):
        with open(settings_path, "r", encoding="utf-8", errors="replace") as fh:
            xml_text = fh.read()
    else:
        xml_text = '<settings version="2">\n</settings>\n'

    xml_text = _upsert_xml_setting(xml_text, "language", "48")
    xml_text = _upsert_xml_setting(xml_text, "tmdb_details", "true")
    xml_text = _upsert_xml_setting(xml_text, "default_player_movies", "stremiobridge.json play_movie")
    xml_text = _upsert_xml_setting(xml_text, "default_player_episodes", "stremiobridge.json play_episode")
    # Performance optimizations: medium (720p) artwork instead of 4K original, RAM cache, disable heavy Fanart.tv/read-ahead
    xml_text = _upsert_xml_setting(xml_text, "artwork_quality", "2")
    xml_text = _upsert_xml_setting(xml_text, "use_mem_cache", "true")
    xml_text = _upsert_xml_setting(xml_text, "max_threads", "10")
    xml_text = _upsert_xml_setting(xml_text, "fanarttv_lookup", "false")
    xml_text = _upsert_xml_setting(xml_text, "widget_fanarttv_lookup", "false")
    xml_text = _upsert_xml_setting(xml_text, "service_fanarttv_lookup", "false")
    xml_text = _upsert_xml_setting(xml_text, "service_listitem_read_ahead", "false")

    with open(settings_path, "w", encoding="utf-8") as fh:
        fh.write(xml_text)

    return player_path


def configure_nimbus_cpaths_db(userdata_dir, cpaths=None):
    """Populate script.nimbus.helper's cpath_cache.db cleanly, removing stale widget entries first."""
    rows = cpaths or build_nimbus_cpaths(userdata_dir)
    helper_data_dir = os.path.join(userdata_dir, "addon_data", "script.nimbus.helper")
    os.makedirs(helper_data_dir, exist_ok=True)
    db_path = os.path.join(helper_data_dir, "cpath_cache.db")

    conn = sqlite3.connect(db_path, timeout=20)
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS custom_paths "
            "(cpath_setting text unique, cpath_path text, cpath_header text, cpath_type text, cpath_label text)"
        )
        # Clear previous managed widget rows so removed/trimmed widgets do not stay orphaned in memory
        conn.execute(
            "DELETE FROM custom_paths WHERE "
            "cpath_setting LIKE 'movie.widget.%' OR "
            "cpath_setting LIKE 'tvshow.widget.%' OR "
            "cpath_setting LIKE 'custom1.widget.%' OR "
            "cpath_setting LIKE 'custom2.widget.%'"
        )
        conn.executemany(
            "INSERT OR REPLACE INTO custom_paths VALUES (?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()
    finally:
        conn.close()
    return db_path


def configure_nimbus_interface(
    addons_dir,
    userdata_dir,
    trailer_delay_secs=DEFAULT_TRAILER_DELAY_SECS,
    trailer_mode="2",
    addon_catalog_widgets=None,
):
    """Write Nimbus cpath_cache.db, unified Home/Filmes/Séries/Continuar XMLs, Timers.xml fix, and skin settings."""
    cpaths = build_nimbus_cpaths(userdata_dir, addon_catalog_widgets=addon_catalog_widgets)
    configure_nimbus_cpaths_db(userdata_dir, cpaths=cpaths)

    nimbus_xml_dir = os.path.join(addons_dir, "skin.nimbus", "xml")
    if os.path.isdir(nimbus_xml_dir):
        for name, content in _build_nimbus_xml_files(cpaths).items():
            with open(os.path.join(nimbus_xml_dir, name), "w", encoding="utf-8") as fh:
                fh.write(content)
        patch_nimbus_trailer_timer(addons_dir)
        patch_nimbus_performance(addons_dir)

    nimbus_data_dir = os.path.join(userdata_dir, "addon_data", "skin.nimbus")
    os.makedirs(nimbus_data_dir, exist_ok=True)
    settings_path = os.path.join(nimbus_data_dir, "settings.xml")
    if os.path.isfile(settings_path):
        with open(settings_path, "r", encoding="utf-8", errors="replace") as fh:
            xml_text = fh.read()
    else:
        xml_text = "<settings>\n</settings>\n"

    delay_str = str(max(1, int(trailer_delay_secs)))
    xml_text = _upsert_xml_setting(xml_text, "firsttimerun", "true", "bool")
    # Nimbus does not read TMDbHelper.ListItem.* properties; disabling its background monitor frees significant CPU
    xml_text = _upsert_xml_setting(xml_text, "tmdbhelper.service", "false", "bool")
    xml_text = _upsert_xml_setting(xml_text, "enable.backgroundblur", "false", "bool")
    xml_text = _upsert_xml_setting(xml_text, "disable.persistentartwork", "true", "bool")
    xml_text = _upsert_xml_setting(xml_text, "homemenunomoviesbutton", "false", "bool")
    xml_text = _upsert_xml_setting(xml_text, "homemenunomoviebutton", "false", "bool")
    xml_text = _upsert_xml_setting(xml_text, "homemenunotvshowsbutton", "false", "bool")
    xml_text = _upsert_xml_setting(xml_text, "homemenunotvshowbutton", "false", "bool")
    xml_text = _upsert_xml_setting(xml_text, "homemenunocustom1button", "false", "bool")
    xml_text = _upsert_xml_setting(xml_text, "homemenunocustom2button", "false", "bool")
    xml_text = _upsert_xml_setting(xml_text, "homemenunoprogramsbutton", "false", "bool")
    for hidden_key in _UNUSED_HOME_MENU_SETTINGS:
        xml_text = _upsert_xml_setting(xml_text, hidden_key, "true", "bool")
    xml_text = _upsert_xml_setting(xml_text, "trailersetting", str(trailer_mode), "string")
    xml_text = _upsert_xml_setting(xml_text, "trailersource", "0", "string")
    xml_text = _upsert_xml_setting(xml_text, "trailerdelaysecs", delay_str, "string")
    xml_text = _upsert_xml_setting(xml_text, "menumovielabel", "Home", "string")
    xml_text = _upsert_xml_setting(xml_text, "menutvshowlabel", "Filmes", "string")
    xml_text = _upsert_xml_setting(xml_text, "menucustom1label", "Séries", "string")
    xml_text = _upsert_xml_setting(xml_text, "menucustom2label", "Continuar Assistindo", "string")
    # Rich card views with previews & synopses for BOTH TMDb Helper and Stremio Bridge:
    # - Movies / TV Shows / Seasons -> Flix (poster cards + Hero backdrop + clearlogo + synopsis)
    # - Episodes -> FlixScape (16:9 episode preview cards + scene stills + full episode synopsis)
    xml_text = _upsert_xml_setting(xml_text, "enable.clearlogo", "true", "bool")
    xml_text = _upsert_xml_setting(xml_text, "skin.forcedview.movies", "Flix", "string")
    xml_text = _upsert_xml_setting(xml_text, "skin.forcedview.tvshows", "Flix", "string")
    xml_text = _upsert_xml_setting(xml_text, "skin.forcedview.seasons", "Flix", "string")
    xml_text = _upsert_xml_setting(xml_text, "skin.forcedview.episodes.inside", "FlixScape", "string")
    xml_text = _upsert_xml_setting(xml_text, "skin.forcedview.episodes.outside", "FlixScape", "string")
    with open(settings_path, "w", encoding="utf-8") as fh:
        fh.write(xml_text)
    return cpaths


def apply_nimbus_card_views(userdata_dir=None):
    """Ensure Nimbus renders Seasons as Flix cards and Episodes as FlixScape 16:9 preview cards with synopses."""
    if userdata_dir:
        nimbus_data_dir = os.path.join(userdata_dir, "addon_data", "skin.nimbus")
        os.makedirs(nimbus_data_dir, exist_ok=True)
        settings_path = os.path.join(nimbus_data_dir, "settings.xml")
        if os.path.isfile(settings_path):
            with open(settings_path, "r", encoding="utf-8", errors="replace") as fh:
                xml_text = fh.read()
        else:
            xml_text = "<settings>\n</settings>\n"
        xml_text = _upsert_xml_setting(xml_text, "enable.clearlogo", "true", "bool")
        xml_text = _upsert_xml_setting(xml_text, "tmdbhelper.service", "false", "bool")
        xml_text = _upsert_xml_setting(xml_text, "enable.backgroundblur", "false", "bool")
        xml_text = _upsert_xml_setting(xml_text, "disable.persistentartwork", "true", "bool")
        for hidden_key in _UNUSED_HOME_MENU_SETTINGS:
            xml_text = _upsert_xml_setting(xml_text, hidden_key, "true", "bool")
        xml_text = _upsert_xml_setting(xml_text, "skin.forcedview.movies", "Flix", "string")
        xml_text = _upsert_xml_setting(xml_text, "skin.forcedview.tvshows", "Flix", "string")
        xml_text = _upsert_xml_setting(xml_text, "skin.forcedview.seasons", "Flix", "string")
        xml_text = _upsert_xml_setting(xml_text, "skin.forcedview.episodes.inside", "FlixScape", "string")
        xml_text = _upsert_xml_setting(xml_text, "skin.forcedview.episodes.outside", "FlixScape", "string")
        with open(settings_path, "w", encoding="utf-8") as fh:
            fh.write(xml_text)

    try:
        import xbmc

        def _set_bool_if_needed(name, desired):
            cur = xbmc.getCondVisibility(f"Skin.HasSetting({name})")
            if desired and not cur:
                xbmc.executebuiltin(f"Skin.SetBool({name})")
            elif not desired and cur:
                xbmc.executebuiltin(f"Skin.Reset({name})")

        def _set_str_if_needed(name, desired):
            if xbmc.getInfoLabel(f"Skin.String({name})") != desired:
                xbmc.executebuiltin(f"Skin.SetString({name},{desired})")

        _set_bool_if_needed("Enable.Clearlogo", True)
        _set_bool_if_needed("tmdbhelper.service", False)
        _set_bool_if_needed("Enable.BackgroundBlur", False)
        _set_bool_if_needed("Disable.PersistentArtwork", True)
        for btn in (
            "HomeMenuNoMusicButton",
            "HomeMenuNoMusicVideoButton",
            "HomeMenuNoTVButton",
            "HomeMenuNoRadioButton",
            "HomeMenuNoPicturesButton",
            "HomeMenuNoWeatherButton",
            "HomeMenuNoGamesButton",
            "HomeMenuNoVideosButton",
            "HomeMenuNoFavButton",
            "HomeMenuNoCustom3Button",
        ):
            _set_bool_if_needed(btn, True)
        _set_str_if_needed("Skin.ForcedView.movies", "Flix")
        _set_str_if_needed("Skin.ForcedView.tvshows", "Flix")
        _set_str_if_needed("Skin.ForcedView.seasons", "Flix")
        _set_str_if_needed("Skin.ForcedView.episodes.inside", "FlixScape")
        _set_str_if_needed("Skin.ForcedView.episodes.outside", "FlixScape")
        _set_str_if_needed("TrailerDelaySecs", str(_get_saved_trailer_delay()))
    except Exception:
        pass


def _get_saved_trailer_delay():
    try:
        import xbmcaddon
        raw_delay = xbmcaddon.Addon("plugin.video.stremiobridge").getSetting("trailer_delay_secs")
        if raw_delay:
            return max(1, int(float(raw_delay)))
    except Exception:
        pass
    return DEFAULT_TRAILER_DELAY_SECS


def refresh_nimbus_widgets(reload_skin=True):
    """Rebuild Nimbus Home widgets (including newly added/removed Stremio addon catalogs) inside Kodi."""
    import xbmc
    import xbmcvfs

    addons_dir = xbmcvfs.translatePath("special://home/addons/")
    userdata_dir = xbmcvfs.translatePath("special://profile/")
    delay = _get_saved_trailer_delay()
    configure_nimbus_interface(addons_dir, userdata_dir, trailer_delay_secs=delay)
    xbmc.executebuiltin("Skin.Reset(HomeMenuNoMoviesButton)")
    xbmc.executebuiltin("Skin.Reset(HomeMenuNoTVShowsButton)")
    xbmc.executebuiltin("Skin.Reset(HomeMenuNoCustom1Button)")
    xbmc.executebuiltin("Skin.Reset(HomeMenuNoCustom2Button)")
    xbmc.executebuiltin("Skin.SetBool(HomeMenuNoCustom3Button)")
    xbmc.executebuiltin("Skin.SetString(MenuMovieLabel,Home)")
    xbmc.executebuiltin("Skin.SetString(MenuTVShowLabel,Filmes)")
    xbmc.executebuiltin("Skin.SetString(MenuCustom1Label,Séries)")
    xbmc.executebuiltin("Skin.SetString(MenuCustom2Label,Continuar Assistindo)")
    if reload_skin:
        xbmc.executebuiltin("ReloadSkin()")


def apply_trailer_speed(trailer_delay_secs=DEFAULT_TRAILER_DELAY_SECS, trailer_mode="2"):
    """Apply Nimbus + YouTube trailer speed settings immediately inside Kodi."""
    import xbmc
    import xbmcvfs

    addons_dir = xbmcvfs.translatePath("special://home/addons/")
    userdata_dir = xbmcvfs.translatePath("special://profile/")
    delay_str = str(max(1, int(trailer_delay_secs)))

    configure_youtube(userdata_dir)
    configure_nimbus_interface(addons_dir, userdata_dir, trailer_delay_secs=delay_str, trailer_mode=str(trailer_mode))
    xbmc.executebuiltin(f"Skin.SetString(trailerSetting,{trailer_mode})")
    xbmc.executebuiltin("Skin.SetString(TrailerSource,0)")
    xbmc.executebuiltin(f"Skin.SetString(TrailerDelaySecs,{delay_str})")


def _jsonrpc(method, params=None):
    import xbmc
    payload = {"jsonrpc": "2.0", "method": method, "id": 1}
    if params is not None:
        payload["params"] = params
    raw = xbmc.executeJSONRPC(json.dumps(payload))
    return json.loads(raw)


def run_full_setup():
    """Install Nimbus + YouTube if needed and configure TMDb Helper, YouTube, and Nimbus inside Kodi."""
    import xbmc
    import xbmcvfs

    addons_dir = xbmcvfs.translatePath("special://home/addons/")
    userdata_dir = xbmcvfs.translatePath("special://profile/")

    newly_installed = ensure_nimbus_installed(addons_dir)
    try:
        newly_installed.extend(ensure_youtube_installed(addons_dir))
    except Exception as exc:
        xbmc.log(f"[plugin.video.stremiobridge] YouTube auto-install warning: {exc}", xbmc.LOGWARNING)

    if newly_installed:
        xbmc.executebuiltin("UpdateLocalAddons")
        xbmc.sleep(1500)
        for addon_id in newly_installed:
            _jsonrpc("Addons.SetAddonEnabled", {"addonid": addon_id, "enabled": True})

    # Ensure YouTube and InputStream Adaptive are enabled even if already extracted
    for yt_id in ("inputstream.adaptive", "plugin.video.youtube"):
        if os.path.isdir(os.path.join(addons_dir, yt_id)):
            try:
                _jsonrpc("Addons.SetAddonEnabled", {"addonid": yt_id, "enabled": True})
            except Exception:
                pass

    trailer_delay = _get_saved_trailer_delay()

    configure_youtube(userdata_dir)
    configure_tmdb_helper(userdata_dir)
    configure_kodi_performance(userdata_dir)
    configure_nimbus_interface(addons_dir, userdata_dir, trailer_delay_secs=trailer_delay, trailer_mode="2")

    try:
        _jsonrpc("Addons.SetAddonEnabled", {"addonid": "resource.language.pt_br", "enabled": True})
        _jsonrpc("Settings.SetSettingValue", {"setting": "locale.language", "value": "resource.language.pt_br"})
    except Exception:
        pass

    current_skin = ""
    try:
        current_skin = (_jsonrpc("Settings.GetSettingValue", {"setting": "lookandfeel.skin"}).get("result") or {}).get("value", "")
    except Exception:
        pass

    if current_skin != "skin.nimbus":
        _jsonrpc("Settings.SetSettingValue", {"setting": "lookandfeel.skin", "value": "skin.nimbus"})
        xbmc.sleep(1000)

    # Synchronize active skin settings in memory and reload skin so unified Home + addon lists apply immediately
    xbmc.executebuiltin("Skin.SetBool(firsttimerun)")
    xbmc.executebuiltin("Skin.Reset(tmdbhelper.service)")
    xbmc.executebuiltin("Skin.Reset(HomeMenuNoMoviesButton)")
    xbmc.executebuiltin("Skin.Reset(HomeMenuNoTVShowsButton)")
    xbmc.executebuiltin("Skin.Reset(HomeMenuNoCustom1Button)")
    xbmc.executebuiltin("Skin.Reset(HomeMenuNoCustom2Button)")
    xbmc.executebuiltin("Skin.SetBool(HomeMenuNoCustom3Button)")
    xbmc.executebuiltin("Skin.SetString(MenuMovieLabel,Home)")
    xbmc.executebuiltin("Skin.SetString(MenuTVShowLabel,Filmes)")
    xbmc.executebuiltin("Skin.SetString(MenuCustom1Label,Séries)")
    xbmc.executebuiltin("Skin.SetString(MenuCustom2Label,Continuar Assistindo)")
    xbmc.executebuiltin("Skin.SetString(trailerSetting,2)")
    xbmc.executebuiltin("Skin.SetString(TrailerSource,0)")
    xbmc.executebuiltin(f"Skin.SetString(TrailerDelaySecs,{trailer_delay})")
    xbmc.executebuiltin("Skin.Reset(TrailerPlaying)")
    apply_nimbus_card_views()
    xbmc.executebuiltin("Dialog.Close(all,true)")
    xbmc.executebuiltin("ReplaceWindow(Home)")
    xbmc.executebuiltin("ReloadSkin()")
    return newly_installed
