# -*- coding: utf-8 -*-
"""Local unit tests for plugin.video.stremiobridge (runs without Kodi)."""

import http.server
import json
import os
import sqlite3
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from resources.lib import setup_wizard, stremio, trailer_resolver, watch_history


class _MockStremioHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        return

    def do_GET(self):  # noqa: N802
        if self.path == "/manifest.json":
            payload = {
                "id": "org.test.bestcine",
                "name": "BestCine Test",
                "version": "1.0.0",
                "logo": "https://cdn.example.com/logo.png",
                "background": "https://cdn.example.com/bg.jpg",
                "description": "Catalogo teste PT-BR",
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
                        "name": "BestCine 720p",
                        "title": "Legendado\nServer A",
                        "url": "https://cdn.example.com/video720.mp4",
                    },
                    {
                        "name": "BestCine 1080p",
                        "title": "🐦‍🔥 Filme Teste\n🇧🇷 Dublado\n👑 Crown",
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
        elif self.path == "/redirect-video":
            self.send_response(302)
            self.send_header("Location", "/final-video.mp4")
            self.end_headers()
            return
        elif self.path == "/final-video.mp4":
            body = b"\x00\x00\x00\x1cftypisom" + b"\x00" * 128
            self.send_response(206)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        elif self.path == "/dead-html":
            body = b"<!DOCTYPE html><html><body>Expired token</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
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
        self.assertEqual(len(streams), 2)
        # 1080p stream should be ranked above 720p stream
        self.assertIn("video.mp4", streams[0]["url"])
        self.assertIn("|User-Agent=CustomUA", streams[0]["url"])
        self.assertIn("Referer=https%3A%2F%2Fsite.example%2F", streams[0]["url"])
        self.assertEqual(streams[0]["logo"], "https://cdn.example.com/logo.png")
        self.assertIn("1080p", streams[0]["display_label"])
        self.assertIn("Dublado", streams[0]["display_label"])
        self.assertIn("Crown", streams[0]["display_label"])
        self.assertNotIn("👑", streams[0]["display_label"])

        subs = stremio.gather_subtitles(addons, "movie", "tt1234567")
        self.assertEqual(len(subs), 1)
        self.assertEqual(subs[0]["url"], "https://subs.example.com/ptbr.srt")

    def test_probe_stream_url_resolves_redirects_and_rejects_html(self):
        good = stremio.probe_stream_url(f"{self.base_url}/redirect-video|User-Agent=CustomUA", timeout=5)
        self.assertTrue(good["ok"])
        self.assertEqual(good["content_type"], "video/mp4")
        self.assertTrue(good["final_url"].endswith("/final-video.mp4|User-Agent=CustomUA"))

        bad_html = stremio.probe_stream_url(f"{self.base_url}/dead-html", timeout=5)
        self.assertFalse(bad_html["ok"])
        self.assertIn("text/html", bad_html["error"])

        bad_404 = stremio.probe_stream_url(f"{self.base_url}/missing-stream.mp4", timeout=5)
        self.assertFalse(bad_404["ok"])
        self.assertEqual(bad_404["status"], 404)

    def test_enrich_catalog_metas_adds_hero_art_and_trailer(self):
        raw_metas = [
            {"id": "tt0816692", "type": "movie", "name": "Interestelar", "poster": "https://img/p.jpg"},
        ]
        saved = {}

        def fake_fetch(mtype, iid, timeout=5):
            return {
                "background": "https://images.metahub.space/background/medium/tt0816692/img",
                "logo": "https://images.metahub.space/logo/medium/tt0816692/img",
                "trailer": "plugin://plugin.video.youtube/play/?video_id=LY19rHKAaAg",
                "releaseInfo": "2014",
                "imdbRating": "8.7",
                "genres": stremio.translate_genres(["Adventure", "Sci-Fi"]),
                "runtime": "169 min",
            }

        with patch.object(stremio, "fetch_cinemeta_enrichment", side_effect=fake_fetch):
            enriched = stremio.enrich_catalog_metas(
                raw_metas,
                "movie",
                cache_get=saved.get,
                cache_save=saved.update,
            )

        self.assertEqual(len(enriched), 1)
        item = enriched[0]
        self.assertEqual(item["name"], "Interestelar")
        self.assertEqual(item["background"], "https://images.metahub.space/background/medium/tt0816692/img")
        self.assertEqual(item["logo"], "https://images.metahub.space/logo/medium/tt0816692/img")
        self.assertEqual(item["trailer"], "plugin://plugin.video.youtube/play/?video_id=LY19rHKAaAg")
        self.assertEqual(item["genres"], ["Aventura", "Ficção Científica"])
        self.assertEqual(stremio.parse_runtime_seconds(item["runtime"]), 169 * 60)
        self.assertIn("tt0816692", saved)

    def test_filter_preferred_streams_by_addon_quality_and_language(self):
        sample = [
            {"addon": "FenixFlix", "quality_key": "4k", "audio_key": "dublado", "url": "https://s/4k-dub.mp4"},
            {"addon": "FenixFlix", "quality_key": "1080p", "audio_key": "dublado", "url": "https://s/1080-dub-1.mp4"},
            {"addon": "FenixFlix", "quality_key": "1080p", "audio_key": "dual", "url": "https://s/1080-dual.mp4"},
            {"addon": "FenixFlix", "quality_key": "1080p", "audio_key": "legendado", "url": "https://s/1080-leg.mp4"},
            {"addon": "OutroAddon", "quality_key": "1080p", "audio_key": "dublado", "url": "https://s/other-1080.mp4"},
        ]
        res = stremio.filter_preferred_streams(sample, "FenixFlix", "1080p", "dublado")
        self.assertEqual([s["url"] for s in res], ["https://s/1080-dub-1.mp4", "https://s/1080-dual.mp4"])

        res_leg = stremio.filter_preferred_streams(sample, "FenixFlix", "1080p", "legendado")
        self.assertEqual([s["url"] for s in res_leg], ["https://s/1080-leg.mp4"])

        res_none = stremio.filter_preferred_streams(sample, "FenixFlix", "4k", "legendado")
        self.assertEqual(res_none, [])


class SetupWizardTests(unittest.TestCase):
    def test_ensure_nimbus_youtube_and_configure_files(self):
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
                for aid in ("inputstream.adaptive", "plugin.video.youtube"):
                    if aid in url:
                        os.makedirs(os.path.join(dest_dir, aid), exist_ok=True)

            installed = setup_wizard.ensure_nimbus_installed(addons_dir, download_fn=fake_download)
            self.assertEqual(set(installed), set(setup_wizard.IVARBRANDT_PACKAGES.keys()))
            self.assertEqual(len(downloaded), 3)

            # Second call should be a no-op because directories already exist
            self.assertEqual(setup_wizard.ensure_nimbus_installed(addons_dir, download_fn=fake_download), [])

            yt_installed = setup_wizard.ensure_youtube_installed(
                addons_dir,
                download_fn=fake_download,
                resolve_fn=lambda: {
                    "inputstream.adaptive": "https://example.test/inputstream.adaptive.zip",
                    "plugin.video.youtube": "https://example.test/plugin.video.youtube.zip",
                },
            )
            self.assertEqual(yt_installed, ["inputstream.adaptive", "plugin.video.youtube"])
            self.assertEqual(setup_wizard.ensure_youtube_installed(addons_dir, download_fn=fake_download), [])

            yt_settings_path = setup_wizard.configure_youtube(userdata_dir)
            with open(yt_settings_path, "r", encoding="utf-8") as fh:
                yt_xml = fh.read()
            self.assertIn('<setting id="kodion.setup_wizard">false</setting>', yt_xml)
            self.assertIn('<setting id="kodion.setup_wizard.forced_runs">2000000000</setting>', yt_xml)
            self.assertIn('<setting id="youtube.language">pt</setting>', yt_xml)
            self.assertIn('<setting id="youtube.region">BR</setting>', yt_xml)
            self.assertIn('<setting id="kodion.mpd.videos">true</setting>', yt_xml)
            self.assertIn('<setting id="kodion.video.quality.isa">true</setting>', yt_xml)
            self.assertIn('<setting id="kodion.mpd.stream.select">1</setting>', yt_xml)
            self.assertIn('<setting id="kodion.mpd.quality.selection">3</setting>', yt_xml)
            self.assertIn('<setting id="kodion.mpd.stream.features">avc1,mp4a,filter</setting>', yt_xml)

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

            # Create a dummy Timers.xml and configured addon manifest to test Timers patch & dynamic Home widgets
            timers_path = os.path.join(addons_dir, "skin.nimbus", "xml", "Timers.xml")
            with open(timers_path, "w", encoding="utf-8") as fh:
                fh.write(
                    '<timers><timer><name>autoplay_trailer_timer</name>'
                    '<onstop condition="!String.IsEmpty(ListItem.IMDBNumber) + String.StartsWith(ListItem.IMDBNumber,tt) + [ControlGroup(2000).HasFocus]">Skin.SetString(TrailerPlaying, true)</onstop>'
                    '<onstop condition="!String.IsEmpty(ListItem.IMDBNumber) + String.StartsWith(ListItem.IMDBNumber,tt) + [ControlGroup(2000).HasFocus]">$VAR[AutoplayTrailerSource]</onstop>'
                    '</timer></timers>'
                )

            sb_data = os.path.join(userdata_dir, "addon_data", "plugin.video.stremiobridge")
            os.makedirs(sb_data, exist_ok=True)
            with open(os.path.join(sb_data, "settings.xml"), "w", encoding="utf-8") as fh:
                fh.write('<settings version="2"><setting id="addon_url_1">https://fenix.test/manifest.json</setting></settings>')
            watch_history.save_cached_manifest(
                sb_data,
                "https://fenix.test/manifest.json",
                {
                    "_base_url": "https://fenix.test",
                    "name": "FenixFlix",
                    "logo": "https://fenix.test/logo.png",
                    "catalogs": [
                        {"type": "movie", "id": "pop", "name": "Filmes Populares"},
                        {"type": "series", "id": "rec", "name": "Séries Recentes"},
                        {"type": "movie", "id": "search_only", "name": "Busca", "extra": [{"name": "search", "isRequired": True}]},
                    ],
                },
            )

            setup_wizard.configure_nimbus_interface(addons_dir, userdata_dir)
            for fname in (
                "script-nimbus-main_menu_movies.xml",
                "script-nimbus-main_menu_tvshows.xml",
                "script-nimbus-main_menu_custom1.xml",
                "script-nimbus-main_menu_custom2.xml",
                "script-nimbus-widget_movies.xml",
                "script-nimbus-widget_tvshows.xml",
                "script-nimbus-widget_custom1.xml",
                "script-nimbus-widget_custom2.xml",
            ):
                self.assertTrue(os.path.isfile(os.path.join(addons_dir, "skin.nimbus", "xml", fname)))

            # Verify Timers.xml got upgraded for TV series (no IMDBNumber blocker) + async SetProperty dispatch
            with open(timers_path, "r", encoding="utf-8") as fh:
                patched_timers = fh.read()
            self.assertIn("!String.IsEmpty(ListItem.Trailer) + !Player.HasMedia", patched_timers)
            self.assertIn("SetProperty(stremiobridge.trailer_req,$INFO[ListItem.Trailer],Home)", patched_timers)
            self.assertNotIn("ListItem.IMDBNumber", patched_timers)

            # Verify unified Home widget XML includes dynamic FenixFlix catalogs (and skipped search-only)
            with open(os.path.join(addons_dir, "skin.nimbus", "xml", "script-nimbus-widget_movies.xml"), "r", encoding="utf-8") as fh:
                home_widgets_xml = fh.read()
            self.assertIn("FenixFlix • Filmes Populares", home_widgets_xml)
            self.assertIn("FenixFlix • Séries Recentes", home_widgets_xml)
            self.assertNotIn("search_only", home_widgets_xml)

            nimbus_settings = os.path.join(userdata_dir, "addon_data", "skin.nimbus", "settings.xml")
            with open(nimbus_settings, "r", encoding="utf-8") as fh:
                nimbus_xml = fh.read()
            self.assertIn('<setting id="tmdbhelper.service" type="bool">true</setting>', nimbus_xml)
            self.assertIn('<setting id="firsttimerun" type="bool">true</setting>', nimbus_xml)
            self.assertIn('<setting id="homemenunocustom1button" type="bool">false</setting>', nimbus_xml)
            self.assertIn('<setting id="homemenunocustom2button" type="bool">false</setting>', nimbus_xml)
            self.assertIn('<setting id="menumovielabel" type="string">Home</setting>', nimbus_xml)
            self.assertIn('<setting id="menutvshowlabel" type="string">Filmes</setting>', nimbus_xml)
            self.assertIn('<setting id="menucustom1label" type="string">Séries</setting>', nimbus_xml)
            self.assertIn('<setting id="menucustom2label" type="string">Continuar Assistindo</setting>', nimbus_xml)
            self.assertIn('<setting id="trailersetting" type="string">2</setting>', nimbus_xml)
            self.assertIn('<setting id="trailersource" type="string">0</setting>', nimbus_xml)
            self.assertIn('<setting id="trailerdelaysecs" type="string">2</setting>', nimbus_xml)

            cpath_db = os.path.join(userdata_dir, "addon_data", "script.nimbus.helper", "cpath_cache.db")
            self.assertTrue(os.path.isfile(cpath_db))
            conn = sqlite3.connect(cpath_db)
            rows = conn.execute("SELECT cpath_setting, cpath_header FROM custom_paths").fetchall()
            conn.close()
            by_key = dict(rows)
            self.assertEqual(by_key["movie.main_menu"], "Home")
            self.assertEqual(by_key["tvshow.main_menu"], "Filmes")
            self.assertEqual(by_key["custom1.main_menu"], "Séries")
            self.assertEqual(by_key["custom2.main_menu"], "Continuar Assistindo")
            self.assertEqual(by_key["movie.widget.6"], "FenixFlix • Filmes Populares")
            self.assertEqual(by_key["movie.widget.7"], "FenixFlix • Séries Recentes")
            self.assertNotIn("movie.widget.10", by_key)


class WatchHistoryTests(unittest.TestCase):
    def test_trailer_resolver_id_audio_priority_and_mpd(self):
        self.assertEqual(
            trailer_resolver.extract_youtube_id("plugin://plugin.video.youtube/play/?video_id=YY4__ZDJCnA"),
            "YY4__ZDJCnA",
        )
        self.assertEqual(
            trailer_resolver.extract_youtube_id("https://youtu.be/LY19rHKAaAg"),
            "LY19rHKAaAg",
        )
        v_fmt = {
            "itag": 136,
            "url": "https://cdn.example/video?a=1&b=2",
            "mimeType": 'video/mp4; codecs="avc1.4D401F"',
            "width": 1280,
            "height": 720,
            "fps": 24,
            "bitrate": 1200000,
            "initRange": {"start": "0", "end": "738"},
            "indexRange": {"start": "739", "end": "1118"},
        }
        # Prefer default/pt track over random German auto-dub
        a_de = {
            "itag": 140,
            "url": "https://cdn.example/audio-de",
            "mimeType": 'audio/mp4; codecs="mp4a.40.2"',
            "bitrate": 128000,
            "initRange": {"start": "0", "end": "722"},
            "indexRange": {"start": "723", "end": "958"},
            "audioTrack": {"id": "de-DE.10", "audioIsDefault": False, "isAutoDubbed": True},
        }
        a_orig = {
            "itag": 140,
            "url": "https://cdn.example/audio-orig",
            "mimeType": 'audio/mp4; codecs="mp4a.40.2"',
            "bitrate": 128000,
            "initRange": {"start": "0", "end": "722"},
            "indexRange": {"start": "723", "end": "958"},
            "audioTrack": {"id": "en-US.4", "audioIsDefault": True, "isAutoDubbed": False},
        }
        picked_audio = trailer_resolver._pick_audio_format([a_de, a_orig])
        self.assertEqual(picked_audio["url"], "https://cdn.example/audio-orig")

        mpd = trailer_resolver.build_dash_mpd(v_fmt, picked_audio, 150)
        self.assertIn('mediaPresentationDuration="PT150S"', mpd)
        self.assertIn('codecs="avc1.4D401F"', mpd)
        self.assertIn('codecs="mp4a.40.2"', mpd)
        self.assertIn("https://cdn.example/video?a=1&amp;b=2", mpd)
        self.assertIn('indexRange="739-1118"', mpd)

    def test_continue_watching_lifecycle_and_manifest_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec = watch_history.set_pending_playback(
                tmp,
                {
                    "media_type": "movie",
                    "imdb": "tt0133093",
                    "title": "Matrix",
                    "poster": "https://img.example/matrix.jpg",
                    "year": 1999,
                },
            )
            self.assertEqual(rec["key"], "movie:tt0133093")
            watch_history.update_progress(tmp, rec, 900, 7200)
            items = watch_history.get_continue_watching(tmp, "movie")
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["resume_time"], 900)
            self.assertAlmostEqual(items[0]["percent"], 12.5)

            # Reaching >= 90% marks completed and removes from Continue Watching
            watch_history.update_progress(tmp, rec, 6600, 7200)
            self.assertEqual(watch_history.get_continue_watching(tmp, "movie"), [])

            # Manifest & Catalog disk caches
            watch_history.save_cached_manifest(tmp, "https://a.example/manifest.json", {"name": "A"})
            self.assertEqual(watch_history.get_cached_manifest(tmp, "https://a.example/manifest.json")["name"], "A")
            watch_history.invalidate_manifest_cache(tmp, "https://a.example/manifest.json")
            self.assertIsNone(watch_history.get_cached_manifest(tmp, "https://a.example/manifest.json"))

            watch_history.save_cached_catalog(tmp, "https://a.example|movie|top", [{"id": "tt1", "name": "Film"}])
            self.assertEqual(watch_history.get_cached_catalog(tmp, "https://a.example|movie|top")[0]["id"], "tt1")


class RouterStubTests(unittest.TestCase):
    def _build_fake_kodi_modules(self):
        resolved = {}
        dir_items = []
        selected_calls = []
        notifications = []
        builtins = []
        settings_store = {
            "addon_url_1": "https://addon.example/manifest.json",
            "auto_play_first": "false",
            "request_timeout": "5",
            "trailer_delay_secs": "1",
        }

        xbmc = types.ModuleType("xbmc")
        xbmc.LOGWARNING = 2
        xbmc.LOGERROR = 4
        xbmc.log = lambda *a, **kw: None
        xbmc.executebuiltin = lambda cmd: builtins.append(cmd)
        xbmc.Player = lambda: types.SimpleNamespace(isPlaying=lambda: False, stop=lambda: None)

        class _FakeAddon:
            def getAddonInfo(self, key):
                return "plugin.video.stremiobridge"

            def getSetting(self, key):
                return settings_store.get(key, "")

            def setSetting(self, key, val):
                settings_store[key] = str(val)

        xbmcaddon = types.ModuleType("xbmcaddon")
        xbmcaddon.Addon = _FakeAddon

        class _FakeListItem:
            def __init__(self, label="", label2="", path=""):
                self.label = label
                self.label2 = label2
                self.path = path
                self.subtitles = []
                self.art = {}
                self.mime_type = ""
                self.content_lookup = True

            def setSubtitles(self, subs):
                self.subtitles = subs

            def setArt(self, art):
                self.art.update(art)

            def setMimeType(self, mime):
                self.mime_type = mime

            def setContentLookup(self, flag):
                self.content_lookup = flag

        window_props = {}

        class _FakeWindow:
            def __init__(self, win_id=10000):
                self.win_id = win_id

            def setProperty(self, k, v):
                window_props[k] = v

            def getProperty(self, k):
                return window_props.get(k, "")

            def clearProperty(self, k):
                window_props.pop(k, None)

        xbmcgui = types.ModuleType("xbmcgui")
        xbmcgui.NOTIFICATION_INFO = 0
        xbmcgui.NOTIFICATION_WARNING = 1
        xbmcgui.NOTIFICATION_ERROR = 2
        xbmcgui.ListItem = _FakeListItem
        xbmcgui.Window = _FakeWindow

        def _fake_select(heading, items, useDetails=False):
            selected_calls.append({"heading": heading, "items": items, "useDetails": useDetails})
            return 0

        xbmcgui.Dialog = lambda: types.SimpleNamespace(
            notification=lambda title, msg, icon=0, ms=4000: notifications.append(
                {"title": title, "msg": msg, "icon": icon}
            ),
            select=_fake_select,
            input=lambda *a, **kw: "https://newaddon.example/manifest.json",
            yesno=lambda *a, **kw: True,
        )

        progress_events = []
        tmp_data_dir = tempfile.mkdtemp(prefix="sb_test_")
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp_data_dir, ignore_errors=True))

        class _FakeProgress:
            def create(self, heading, msg=""):
                progress_events.append(("create", heading, msg))

            def update(self, pct, msg=""):
                progress_events.append(("update", pct, msg))

            def iscanceled(self):
                return False

            def close(self):
                progress_events.append(("close",))

        xbmcgui.DialogProgress = _FakeProgress

        xbmcplugin = types.ModuleType("xbmcplugin")
        xbmcplugin.setContent = lambda handle, content: None
        xbmcplugin.addDirectoryItem = lambda handle, url, li, isFolder=False: dir_items.append(
            {"url": url, "li": li, "isFolder": isFolder}
        )
        xbmcplugin.endOfDirectory = lambda handle: None
        xbmcplugin.setResolvedUrl = lambda handle, ok, li: resolved.update(
            {
                "handle": handle,
                "ok": ok,
                "path": li.path,
                "subtitles": li.subtitles,
                "art": li.art,
                "mime_type": li.mime_type,
                "content_lookup": li.content_lookup,
            }
        )

        xbmcvfs = types.ModuleType("xbmcvfs")
        xbmcvfs.translatePath = lambda p: tmp_data_dir

        fake_modules = {
            "xbmc": xbmc,
            "xbmcaddon": xbmcaddon,
            "xbmcgui": xbmcgui,
            "xbmcplugin": xbmcplugin,
            "xbmcvfs": xbmcvfs,
        }
        return fake_modules, resolved, dir_items, selected_calls, notifications, builtins, settings_store

    def test_action_home_loads_addon_artwork(self):
        fake_modules, _, dir_items, _, _, _, _ = self._build_fake_kodi_modules()
        with patch.dict(sys.modules, fake_modules):
            with patch.object(sys, "argv", ["plugin://plugin.video.stremiobridge/", "7", ""]):
                if "default" in sys.modules:
                    del sys.modules["default"]
                import default as router_mod

                with patch.object(
                    stremio,
                    "fetch_manifest",
                    return_value={
                        "_base_url": "https://addon.example",
                        "name": "FenixFlix",
                        "logo": "https://cdn.example/fenix.png",
                        "background": "https://cdn.example/bg.jpg",
                        "catalogs": [{"type": "movie", "id": "pop", "name": "Filmes Populares"}],
                    },
                ):
                    router_mod.main()

        self.assertGreaterEqual(len(dir_items), 3)
        addon_entry = dir_items[0]
        self.assertTrue(addon_entry["isFolder"])
        self.assertIn("action=addon", addon_entry["url"])
        self.assertEqual(addon_entry["li"].art["thumb"], "https://cdn.example/fenix.png")
        self.assertEqual(addon_entry["li"].art["fanart"], "https://cdn.example/bg.jpg")

    def test_action_add_addon_fetches_logo_saves_and_refreshes(self):
        fake_modules, _, _, _, notifications, builtins, settings_store = self._build_fake_kodi_modules()
        with patch.dict(sys.modules, fake_modules):
            with patch.object(sys, "argv", ["plugin://plugin.video.stremiobridge/", "7", "?action=add_addon"]):
                if "default" in sys.modules:
                    del sys.modules["default"]
                import default as router_mod

                with patch.object(
                    stremio,
                    "fetch_manifest",
                    return_value={
                        "_base_url": "https://newaddon.example",
                        "name": "BestCine",
                        "logo": "https://cdn.example/bestcine.png",
                        "resources": ["catalog", "stream"],
                        "catalogs": [{"type": "movie", "id": "top", "name": "Top"}],
                    },
                ):
                    router_mod.main()

        self.assertEqual(settings_store["addon_url_2"], "https://newaddon.example/manifest.json")
        self.assertEqual(notifications[0]["title"], "BestCine")
        self.assertEqual(notifications[0]["icon"], "https://cdn.example/bestcine.png")
        self.assertIn("Container.Refresh", builtins)

    def test_action_play_uses_detailed_dialog_and_resolves_stream(self):
        fake_modules, resolved, _, selected_calls, _, _, _ = self._build_fake_kodi_modules()

        with patch.dict(sys.modules, fake_modules):
            with patch.object(sys, "argv", ["plugin://plugin.video.stremiobridge/", "7", "?action=play&type=movie&imdb=tt1234567&title=Matrix"]):
                if "default" in sys.modules:
                    del sys.modules["default"]
                import default as router_mod

                with patch.object(
                    stremio,
                    "fetch_manifest",
                    return_value={
                        "_base_url": "https://addon.example",
                        "name": "BestCine",
                        "logo": "https://cdn.example/logo.png",
                        "resources": ["stream", "subtitles"],
                        "types": ["movie"],
                    },
                ), patch.object(
                    stremio,
                    "gather_streams",
                    return_value=[
                        {
                            "addon": "BestCine",
                            "logo": "https://cdn.example/logo.png",
                            "label": "[BestCine 1080p] Dublado",
                            "display_label": "[B][COLOR FF4FC3F7]1080p[/COLOR][/B]  •  Dublado",
                            "display_label2": "BestCine  •  Matrix",
                            "url": "https://cdn.example/video.mp4",
                        },
                        {
                            "addon": "BestCine",
                            "logo": "https://cdn.example/logo.png",
                            "label": "[BestCine 720p] Legendado",
                            "display_label": "[B][COLOR FF81C784]720p[/COLOR][/B]  •  Legendado",
                            "display_label2": "BestCine  •  Matrix",
                            "url": "https://cdn.example/video720.mp4",
                        },
                    ],
                ), patch.object(
                    stremio,
                    "gather_subtitles",
                    return_value=[{"url": "https://subs.example/ptbr.srt", "lang": "por"}],
                ), patch.object(
                    stremio,
                    "probe_stream_url",
                    return_value={
                        "ok": True,
                        "final_url": "https://direct-cdn.example/video.mp4",
                        "content_type": "video/mp4",
                        "status": 206,
                        "error": "",
                    },
                ):
                    router_mod.main()

        self.assertEqual(len(selected_calls), 1)
        self.assertTrue(selected_calls[0]["useDetails"])
        self.assertEqual(selected_calls[0]["items"][0].art["thumb"], "https://cdn.example/logo.png")
        self.assertTrue(resolved["ok"])
        self.assertEqual(resolved["path"], "https://direct-cdn.example/video.mp4")
        self.assertEqual(resolved["mime_type"], "video/mp4")
        self.assertFalse(resolved["content_lookup"])
        self.assertEqual(resolved["subtitles"], ["https://subs.example/ptbr.srt"])

    def test_auto_select_retries_same_criteria_then_falls_back_to_list(self):
        fake_modules, resolved, _, selected_calls, notifications, _, settings_store = self._build_fake_kodi_modules()
        settings_store["auto_play_first"] = "true"
        settings_store["preferred_addon"] = "FenixFlix"
        settings_store["preferred_quality"] = "1080p"
        settings_store["preferred_language"] = "dublado"

        sample_streams = [
            {
                "addon": "FenixFlix",
                "logo": "",
                "label": "[FenixFlix 4K] Dublado Zeus",
                "display_label": "4K • Dublado • Zeus",
                "display_label2": "FenixFlix",
                "quality_key": "4k",
                "audio_key": "dublado",
                "url": "https://cdn/4k-ok.mp4",
            },
            {
                "addon": "FenixFlix",
                "logo": "",
                "label": "[FenixFlix 1080p] Dublado S1",
                "display_label": "1080p • Dublado • S1",
                "display_label2": "FenixFlix",
                "quality_key": "1080p",
                "audio_key": "dublado",
                "url": "https://cdn/1080-fail-1.mp4",
            },
            {
                "addon": "FenixFlix",
                "logo": "",
                "label": "[FenixFlix 1080p] Dublado S2",
                "display_label": "1080p • Dublado • S2",
                "display_label2": "FenixFlix",
                "quality_key": "1080p",
                "audio_key": "dublado",
                "url": "https://cdn/1080-ok-2.mp4",
            },
        ]

        # Scenario 1: First matching 1080p Dublado fails -> automatically tries second 1080p Dublado -> succeeds without dialog!
        probed_urls = []

        def fake_probe_retry(url, timeout=8):
            probed_urls.append(url)
            if "fail" in url:
                return {"ok": False, "final_url": url, "content_type": "text/html", "status": 200, "error": "HTML"}
            return {"ok": True, "final_url": url, "content_type": "video/mp4", "status": 206, "error": ""}

        with patch.dict(sys.modules, fake_modules):
            with patch.object(sys, "argv", ["plugin://plugin.video.stremiobridge/", "7", "?action=play&type=movie&imdb=tt1234567&title=Matrix"]):
                if "default" in sys.modules:
                    del sys.modules["default"]
                import default as router_mod

                with patch.object(
                    stremio,
                    "fetch_manifest",
                    return_value={"_base_url": "https://addon.example", "name": "FenixFlix", "resources": ["stream"], "types": ["movie"]},
                ), patch.object(stremio, "gather_streams", return_value=sample_streams), patch.object(
                    stremio, "gather_subtitles", return_value=[]
                ), patch.object(stremio, "probe_stream_url", side_effect=fake_probe_retry):
                    router_mod.main()

        self.assertEqual(probed_urls, ["https://cdn/1080-fail-1.mp4", "https://cdn/1080-ok-2.mp4"])
        self.assertEqual(len(selected_calls), 0)
        self.assertTrue(resolved["ok"])
        self.assertEqual(resolved["path"], "https://cdn/1080-ok-2.mp4")

        # Scenario 2: ALL matching 1080p Dublado fail -> falls back to full list (with failed marked [OFFLINE]) and plays selected 4K!
        resolved.clear()
        selected_calls.clear()
        notifications.clear()
        probed_urls.clear()

        def fake_probe_all_1080_fail(url, timeout=8):
            probed_urls.append(url)
            if "1080" in url:
                return {"ok": False, "final_url": url, "content_type": "", "status": 502, "error": "HTTP 502"}
            return {"ok": True, "final_url": url, "content_type": "video/mp4", "status": 206, "error": ""}

        with patch.dict(sys.modules, fake_modules):
            with patch.object(sys, "argv", ["plugin://plugin.video.stremiobridge/", "7", "?action=play&type=movie&imdb=tt1234567&title=Matrix"]):
                if "default" in sys.modules:
                    del sys.modules["default"]
                import default as router_mod

                with patch.object(
                    stremio,
                    "fetch_manifest",
                    return_value={"_base_url": "https://addon.example", "name": "FenixFlix", "resources": ["stream"], "types": ["movie"]},
                ), patch.object(stremio, "gather_streams", return_value=sample_streams), patch.object(
                    stremio, "gather_subtitles", return_value=[]
                ), patch.object(stremio, "probe_stream_url", side_effect=fake_probe_all_1080_fail):
                    router_mod.main()

        # Probed both 1080p candidates, then opened picker (index 0 = 4K ok), and resolved 4K
        self.assertEqual(probed_urls, ["https://cdn/1080-fail-1.mp4", "https://cdn/1080-ok-2.mp4", "https://cdn/4k-ok.mp4"])
        self.assertEqual(len(selected_calls), 1)
        self.assertIn("[OFFLINE]", selected_calls[0]["items"][1].label)
        self.assertIn("[OFFLINE]", selected_calls[0]["items"][2].label)
        self.assertTrue(resolved["ok"])
        self.assertEqual(resolved["path"], "https://cdn/4k-ok.mp4")


if __name__ == "__main__":
    unittest.main(verbosity=2)
