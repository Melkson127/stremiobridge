# -*- coding: utf-8 -*-
"""Automatic installer and configurator for Nimbus skin and TMDb Helper (pt-BR)."""

import io
import json
import os
import re
from urllib.request import Request, urlopen
import zipfile

IVARBRANDT_PACKAGES = {
    "repository.ivarbrandt": "https://ivarbrandt.github.io/repository.ivarbrandt-1.0.3.zip",
    "script.nimbus.helper": "https://ivarbrandt.github.io/packages/script.nimbus.helper/script.nimbus.helper-0.0.52.zip",
    "skin.nimbus": "https://ivarbrandt.github.io/packages/skin.nimbus/skin.nimbus-0.1.43.zip",
}

TMDB_PLAYER_JSON = {
    "name": "Stremio Bridge",
    "plugin": "plugin.video.stremiobridge",
    "priority": 100,
    "is_resolvable": "true",
    "assert": {
        "play_movie": ["imdb"],
        "play_episode": ["imdb", "season", "episode"],
    },
    "play_movie": "plugin://plugin.video.stremiobridge/?action=play&type=movie&imdb={imdb}&title={title_url}",
    "play_episode": "plugin://plugin.video.stremiobridge/?action=play&type=series&imdb={imdb}&season={season}&episode={episode}&title={showname_url}",
}

MOVIES_MAIN_MENU_XML = """<?xml version="1.0" encoding="UTF-8"?>
<includes>
  <include name="MoviesMainMenu">
    <item>
      <label>Filmes</label>
      <onclick>ActivateWindow(Videos,plugin://plugin.video.themoviedb.helper/?info=trending_day&amp;tmdb_type=movie,return)</onclick>
      <property name="menu_id">$NUMBER[19000]</property>
      <property name="id">movies</property>
      <visible>!Skin.HasSetting(HomeMenuNoMovieButton)</visible>
    </item>
  </include>
</includes>
"""

TVSHOWS_MAIN_MENU_XML = """<?xml version="1.0" encoding="UTF-8"?>
<includes>
  <include name="TVShowsMainMenu">
    <item>
      <label>Series</label>
      <onclick>ActivateWindow(Videos,plugin://plugin.video.themoviedb.helper/?info=trending_day&amp;tmdb_type=tv,return)</onclick>
      <property name="menu_id">$NUMBER[22000]</property>
      <property name="id">tvshows</property>
      <visible>!Skin.HasSetting(HomeMenuNoTVShowButton)</visible>
    </item>
  </include>
</includes>
"""

MOVIES_WIDGETS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<includes>
  <include name="MovieWidgets">
    <include content="WidgetListPoster">
      <param name="content_path" value="plugin://plugin.video.themoviedb.helper/?info=trending_day&amp;tmdb_type=movie"/>
      <param name="widget_header" value="Filmes em Alta"/>
      <param name="widget_target" value="videos"/>
      <param name="list_id" value="19010"/>
    </include>
    <include content="WidgetListPoster">
      <param name="content_path" value="plugin://plugin.video.themoviedb.helper/?info=popular&amp;tmdb_type=movie"/>
      <param name="widget_header" value="Filmes Populares"/>
      <param name="widget_target" value="videos"/>
      <param name="list_id" value="19011"/>
    </include>
  </include>
</includes>
"""

TVSHOWS_WIDGETS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<includes>
  <include name="TVShowWidgets">
    <include content="WidgetListPoster">
      <param name="content_path" value="plugin://plugin.video.themoviedb.helper/?info=trending_day&amp;tmdb_type=tv"/>
      <param name="widget_header" value="Series em Alta"/>
      <param name="widget_target" value="videos"/>
      <param name="list_id" value="22010"/>
    </include>
    <include content="WidgetListPoster">
      <param name="content_path" value="plugin://plugin.video.themoviedb.helper/?info=popular&amp;tmdb_type=tv"/>
      <param name="widget_header" value="Series Populares"/>
      <param name="widget_target" value="videos"/>
      <param name="list_id" value="22011"/>
    </include>
  </include>
</includes>
"""


def _download_and_extract(url, dest_dir, timeout=30):
    req = Request(url, headers={"User-Agent": "StremioBridge/1.0 (Kodi)"})
    with urlopen(req, timeout=timeout) as resp:
        data = resp.read()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        zf.extractall(dest_dir)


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

    with open(settings_path, "w", encoding="utf-8") as fh:
        fh.write(xml_text)

    return player_path


def configure_nimbus_interface(addons_dir, userdata_dir):
    """Write Nimbus Home menu/widget XMLs and enable TMDb Helper service."""
    nimbus_xml_dir = os.path.join(addons_dir, "skin.nimbus", "xml")
    if os.path.isdir(nimbus_xml_dir):
        files = {
            "script-nimbus-main_menu_movies.xml": MOVIES_MAIN_MENU_XML,
            "script-nimbus-main_menu_tvshows.xml": TVSHOWS_MAIN_MENU_XML,
            "script-nimbus-widget_movies.xml": MOVIES_WIDGETS_XML,
            "script-nimbus-widget_tvshows.xml": TVSHOWS_WIDGETS_XML,
        }
        for name, content in files.items():
            with open(os.path.join(nimbus_xml_dir, name), "w", encoding="utf-8") as fh:
                fh.write(content)

    nimbus_data_dir = os.path.join(userdata_dir, "addon_data", "skin.nimbus")
    os.makedirs(nimbus_data_dir, exist_ok=True)
    settings_path = os.path.join(nimbus_data_dir, "settings.xml")
    if os.path.isfile(settings_path):
        with open(settings_path, "r", encoding="utf-8", errors="replace") as fh:
            xml_text = fh.read()
    else:
        xml_text = "<settings>\n</settings>\n"

    xml_text = _upsert_xml_setting(xml_text, "tmdbhelper.service", "true", "bool")
    xml_text = _upsert_xml_setting(xml_text, "trailersetting", "0", "string")
    with open(settings_path, "w", encoding="utf-8") as fh:
        fh.write(xml_text)


def _jsonrpc(method, params=None):
    import xbmc
    payload = {"jsonrpc": "2.0", "method": method, "id": 1}
    if params is not None:
        payload["params"] = params
    raw = xbmc.executeJSONRPC(json.dumps(payload))
    return json.loads(raw)


def run_full_setup():
    """Install Nimbus if needed and configure TMDb Helper + Nimbus inside Kodi."""
    import xbmc
    import xbmcvfs

    addons_dir = xbmcvfs.translatePath("special://home/addons/")
    userdata_dir = xbmcvfs.translatePath("special://profile/")

    newly_installed = ensure_nimbus_installed(addons_dir)
    if newly_installed:
        xbmc.executebuiltin("UpdateLocalAddons")
        xbmc.sleep(1500)
        for addon_id in newly_installed:
            _jsonrpc("Addons.SetAddonEnabled", {"addonid": addon_id, "enabled": True})

    configure_tmdb_helper(userdata_dir)
    configure_nimbus_interface(addons_dir, userdata_dir)

    try:
        _jsonrpc("Addons.SetAddonEnabled", {"addonid": "resource.language.pt_br", "enabled": True})
        _jsonrpc("Settings.SetSettingValue", {"setting": "locale.language", "value": "resource.language.pt_br"})
    except Exception:
        pass

    _jsonrpc("Settings.SetSettingValue", {"setting": "lookandfeel.skin", "value": "skin.nimbus"})
    return newly_installed
