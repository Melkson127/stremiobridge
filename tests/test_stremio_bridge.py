# -*- coding: utf-8 -*-
"""Local unit tests for plugin.video.stremiobridge (runs without Kodi)."""

import http.server
import json
import os
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from resources.lib import setup_wizard, stremio


class _MockStremioHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        return

    def do_GET(self):  # noqa: N802
        if self.path == "/manifest.json":
            payload = {
                "id": "org.test.bestcine",
                "name": "BestCine Test",
                "version": "1.0.0",
                "resources": ["catalog", "stream", "subtitles"],
                "types": ["movie", "series"],
                "idPrefixes": ["tt"],
                "catalogs": [{"type": "movie", "id": "top", "name": "Top Filmes"}],
            }
        elif self.path == "/catalog/movie/top.json":
            payload = {
                "metas": [
                    {
                        "id": "tt1234567",
                        "type": "movie",
                        "name": "Filme Teste",
                        "description": "Sinopse em PT-BR",
                        "releaseInfo": "2026",
                    }
                ]
            }
        elif self.path == "/stream/movie/tt1234567.json":
            payload = {
                "streams": [
                    {
                        "name": "BestCine 1080p",
                        "title": "Dublado PT-BR",
                        "url": "https://cdn.example.com/video.mp4",
                        "behaviorHints": {
                            "proxyHeaders": {
                                "request": {"User-Agent": "CustomUA", "Referer": "https://site.example/"}
                            }
                        },
                    },
                    {
                        "name": "P2P Ignorado",
                        "infoHash": "0123456789abcdef0123456789abcdef01234567",
                    },
                ]
            }
        elif self.path == "/subtitles/movie/tt1234567.json":
            payload = {
                "subtitles": [
                    {"url": "https://subs.example.com/ptbr.srt", "lang": "por"},
                ]
            }
        else:
            self.send_response(404)
            self.end_headers()
            return

        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class StremioClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockStremioHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_url_normalization_and_video_id(self):
        self.assertEqual(
            stremio.normalize_base_url("stremio://example.com/manifest.json"),
            "https://example.com",
        )
        self.assertEqual(
            stremio.manifest_url_for("https://example.com/"),
            "https://example.com/manifest.json",
        )
        self.assertEqual(stremio.build_video_id("movie", "tt1234567"), "tt1234567")
        self.assertEqual(stremio.build_video_id("series", "tt1234567", 2, 5), "tt1234567:2:5")

    def test_fetch_manifest_catalog_streams_and_subtitles(self):
        manifest = stremio.fetch_manifest(f"{self.base_url}/manifest.json")
        self.assertEqual(manifest["name"], "BestCine Test")

        metas = stremio.get_catalog(self.base_url, "movie", "top")
        self.assertEqual(len(metas), 1)
        self.assertEqual(metas[0]["name"], "Filme Teste")

        addons = [{"base_url": manifest["_base_url"], "manifest": manifest}]
        streams = stremio.gather_streams(addons, "movie", "tt1234567")
        self.assertEqual(len(streams), 1)
        self.assertIn("|User-Agent=CustomUA", streams[0]["url"])
        self.assertIn("Referer=https%3A%2F%2Fsite.example%2F", streams[0]["url"])

        subs = stremio.gather_subtitles(addons, "movie", "tt1234567")
        self.assertEqual(len(subs), 1)
        self.assertEqual(subs[0]["url"], "https://subs.example.com/ptbr.srt")


class SetupWizardTests(unittest.TestCase):
    def test_ensure_nimbus_and_configure_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            addons_dir = os.path.join(tmp, "addons")
            userdata_dir = os.path.join(tmp, "userdata")

            downloaded = []

            def fake_download(url, dest_dir):
                downloaded.append(url)
                for aid, pkg_url in setup_wizard.IVARBRANDT_PACKAGES.items():
                    if pkg_url == url:
                        target = os.path.join(dest_dir, aid)
                        if aid == "skin.nimbus":
                            os.makedirs(os.path.join(target, "xml"), exist_ok=True)
                        else:
                            os.makedirs(target, exist_ok=True)

            installed = setup_wizard.ensure_nimbus_installed(addons_dir, download_fn=fake_download)
            self.assertEqual(set(installed), set(setup_wizard.IVARBRANDT_PACKAGES.keys()))
            self.assertEqual(len(downloaded), 3)

            # Second call should be a no-op because directories already exist
            self.assertEqual(setup_wizard.ensure_nimbus_installed(addons_dir, download_fn=fake_download), [])

            player_path = setup_wizard.configure_tmdb_helper(userdata_dir)
            self.assertTrue(os.path.isfile(player_path))
            with open(player_path, "r", encoding="utf-8") as fh:
                player_data = json.load(fh)
            self.assertEqual(player_data["plugin"], "plugin.video.stremiobridge")

            tmdb_settings = os.path.join(
                userdata_dir, "addon_data", "plugin.video.themoviedb.helper", "settings.xml"
            )
            with open(tmdb_settings, "r", encoding="utf-8") as fh:
                tmdb_xml = fh.read()
            self.assertIn('<setting id="language">48</setting>', tmdb_xml)
            self.assertIn('<setting id="default_player_movies">stremiobridge.json play_movie</setting>', tmdb_xml)

            setup_wizard.configure_nimbus_interface(addons_dir, userdata_dir)
            for fname in (
                "script-nimbus-main_menu_movies.xml",
                "script-nimbus-main_menu_tvshows.xml",
                "script-nimbus-widget_movies.xml",
                "script-nimbus-widget_tvshows.xml",
            ):
                self.assertTrue(os.path.isfile(os.path.join(addons_dir, "skin.nimbus", "xml", fname)))

            nimbus_settings = os.path.join(userdata_dir, "addon_data", "skin.nimbus", "settings.xml")
            with open(nimbus_settings, "r", encoding="utf-8") as fh:
                nimbus_xml = fh.read()
            self.assertIn('<setting id="tmdbhelper.service" type="bool">true</setting>', nimbus_xml)


class RouterStubTests(unittest.TestCase):
    def test_action_play_resolves_stream_with_mocked_kodi(self):
        resolved = {}

        xbmc = types.ModuleType("xbmc")
        xbmc.LOGWARNING = 2
        xbmc.LOGERROR = 4
        xbmc.log = lambda *a, **kw: None

        class _FakeAddon:
            def getAddonInfo(self, key):
                return "plugin.video.stremiobridge"

            def getSetting(self, key):
                if key == "addon_url_1":
                    return "https://addon.example/manifest.json"
                if key == "auto_play_first":
                    return "true"
                if key == "request_timeout":
                    return "5"
                return ""

        xbmcaddon = types.ModuleType("xbmcaddon")
        xbmcaddon.Addon = _FakeAddon

        class _FakeListItem:
            def __init__(self, label="", path=""):
                self.label = label
                self.path = path
                self.subtitles = []

            def setSubtitles(self, subs):
                self.subtitles = subs

        xbmcgui = types.ModuleType("xbmcgui")
        xbmcgui.NOTIFICATION_INFO = 0
        xbmcgui.NOTIFICATION_WARNING = 1
        xbmcgui.NOTIFICATION_ERROR = 2
        xbmcgui.ListItem = _FakeListItem
        xbmcgui.Dialog = lambda: types.SimpleNamespace(
            notification=lambda *a, **kw: None,
            select=lambda *a, **kw: 0,
        )

        xbmcplugin = types.ModuleType("xbmcplugin")
        xbmcplugin.setResolvedUrl = lambda handle, ok, li: resolved.update(
            {"handle": handle, "ok": ok, "path": li.path, "subtitles": li.subtitles}
        )

        xbmcvfs = types.ModuleType("xbmcvfs")
        xbmcvfs.translatePath = lambda p: p

        fake_modules = {
            "xbmc": xbmc,
            "xbmcaddon": xbmcaddon,
            "xbmcgui": xbmcgui,
            "xbmcplugin": xbmcplugin,
            "xbmcvfs": xbmcvfs,
        }

        with patch.dict(sys.modules, fake_modules):
            with patch.object(sys, "argv", ["plugin://plugin.video.stremiobridge/", "7", "?action=play&type=movie&imdb=tt1234567"]):
                if "default" in sys.modules:
                    del sys.modules["default"]
                import default as router_mod

                with patch.object(
                    stremio,
                    "fetch_manifest",
                    return_value={
                        "_base_url": "https://addon.example",
                        "name": "BestCine",
                        "resources": ["stream", "subtitles"],
                        "types": ["movie"],
                    },
                ), patch.object(
                    stremio,
                    "gather_streams",
                    return_value=[{"label": "BestCine 1080p", "url": "https://cdn.example/video.mp4"}],
                ), patch.object(
                    stremio,
                    "gather_subtitles",
                    return_value=[{"url": "https://subs.example/ptbr.srt", "lang": "por"}],
                ):
                    router_mod.main()

        self.assertTrue(resolved["ok"])
        self.assertEqual(resolved["path"], "https://cdn.example/video.mp4")
        self.assertEqual(resolved["subtitles"], ["https://subs.example/ptbr.srt"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
