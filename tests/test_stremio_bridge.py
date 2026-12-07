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

from resources.lib import intro_skipper, setup_wizard, skip_overlay, stream_picker, stremio, trailer_resolver, watch_history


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

    def test_group_series_seasons_and_find_next_episode(self):
        sample_meta = {
            "name": "Serie Teste",
            "poster": "https://img/poster.jpg",
            "background": "https://img/bg.jpg",
            "logo": "https://img/logo.png",
            "releaseInfo": "2024",
            "videos": [
                {"season": 0, "episode": 1, "name": "Making Of"},
                {"season": 2, "episode": 1, "name": "S2 Start", "thumbnail": "https://img/s2e1.jpg", "overview": "Plot S2E1"},
                {"season": 1, "episode": 2, "name": "Ep Two", "thumbnail": "https://img/s1e2.jpg", "overview": "Plot S1E2"},
                {"season": 1, "episode": 1, "name": "Pilot", "thumbnail": "https://img/s1e1.jpg", "overview": "Plot S1E1"},
            ],
        }
        grouped = stremio.group_series_seasons(sample_meta)
        self.assertEqual([s for s, _ in grouped], [1, 2, 0])
        self.assertEqual([e["_episode"] for e in grouped[0][1]], [1, 2])

        with patch.object(stremio, "get_series_meta_enriched", return_value=sample_meta):
            nxt1 = stremio.find_next_episode("tt9999999", 1, 1)
            self.assertEqual((nxt1["season"], nxt1["episode"], nxt1["title"]), (1, 2, "Ep Two"))
            nxt2 = stremio.find_next_episode("tt9999999", 1, 2)
            self.assertEqual((nxt2["season"], nxt2["episode"], nxt2["title"]), (2, 1, "S2 Start"))
            self.assertIsNone(stremio.find_next_episode("tt9999999", 2, 1))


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
            self.assertIn('<setting id="kodion.mpd.videos">false</setting>', yt_xml)
            self.assertIn('<setting id="kodion.video.quality.isa">true</setting>', yt_xml)
            self.assertIn('<setting id="kodion.video.stream.select">1</setting>', yt_xml)
            self.assertIn('<setting id="kodion.video.quality">3</setting>', yt_xml)
            self.assertIn('<setting id="youtube.http.stream_redirect">false</setting>', yt_xml)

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
            self.assertIn('<setting id="artwork_quality">2</setting>', tmdb_xml)
            self.assertIn('<setting id="use_mem_cache">true</setting>', tmdb_xml)
            self.assertIn('<setting id="widget_fanarttv_lookup">false</setting>', tmdb_xml)

            adv_path = setup_wizard.configure_kodi_performance(userdata_dir)
            self.assertTrue(os.path.isfile(adv_path))
            with open(adv_path, "r", encoding="utf-8") as fh:
                adv_xml = fh.read()
            self.assertIn("<algorithmdirtyregions>3</algorithmdirtyregions>", adv_xml)
            self.assertIn("<fanartres>720</fanartres>", adv_xml)

            # Create a dummy Includes_Animations.xml to verify GlowPulse + slide optimization
            anim_path = os.path.join(addons_dir, "skin.nimbus", "xml", "Includes_Animations.xml")
            with open(anim_path, "w", encoding="utf-8") as fh:
                fh.write(
                    '<includes><include name="GlowPulse">'
                    '<animation type="Conditional" condition="true" pulse="true">'
                    '<effect type="zoom" time="1733" start="97" end="100"/></animation></include>'
                    '<animation effect="slide" end="0,-184" time="500"/></includes>'
                )

            # Create a dummy Timers.xml, Includes.xml, and configured addon manifest to test trailer patches & dynamic Home widgets
            timers_path = os.path.join(addons_dir, "skin.nimbus", "xml", "Timers.xml")
            with open(timers_path, "w", encoding="utf-8") as fh:
                fh.write(
                    '<timers><timer><name>autoplay_trailer_timer</name>'
                    '<onstop condition="!String.IsEmpty(ListItem.IMDBNumber) + String.StartsWith(ListItem.IMDBNumber,tt) + [ControlGroup(2000).HasFocus]">Skin.SetString(TrailerPlaying, true)</onstop>'
                    '<onstop condition="!String.IsEmpty(ListItem.IMDBNumber) + String.StartsWith(ListItem.IMDBNumber,tt) + [ControlGroup(2000).HasFocus]">$VAR[AutoplayTrailerSource]</onstop>'
                    '</timer></timers>'
                )
            includes_path = os.path.join(addons_dir, "skin.nimbus", "xml", "Includes.xml")
            with open(includes_path, "w", encoding="utf-8") as fh:
                fh.write(
                    '<includes><include name="HomeTrailerControl"><control type="button">'
                    '<onfocus condition="!Player.HasMedia + String.IsEqual(Skin.String(trailerSetting),2) '
                    '+ String.IsEmpty(Skin.String(TrailerPlaying))">Skin.TimerStart(autoplay_trailer_timer)</onfocus>'
                    '<onunfocus condition="!String.IsEmpty(Skin.String(TrailerPlaying))">Skin.Reset(TrailerPlaying)</onunfocus>'
                    '</control></include></includes>'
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

            # Verify Timers.xml + Includes.xml patches (TV series fix, StreamPicker guard, async direct-HTTPS trigger)
            with open(timers_path, "r", encoding="utf-8") as fh:
                patched_timers = fh.read()
            self.assertIn("!String.IsEmpty(ListItem.Trailer) + !Player.HasMedia", patched_timers)
            self.assertIn("!Window.IsVisible(StreamPicker.xml)", patched_timers)
            self.assertIn("SetProperty(stremiobridge.trailer_req,$INFO[ListItem.Trailer],Home)", patched_timers)
            self.assertNotIn("ListItem.IMDBNumber", patched_timers)
            with open(includes_path, "r", encoding="utf-8") as fh:
                patched_includes = fh.read()
            self.assertIn(
                '<onfocus condition="String.IsEqual(Skin.String(trailerSetting),2)">Skin.TimerStart(autoplay_trailer_timer)</onfocus>',
                patched_includes,
            )
            self.assertIn("<onunfocus>ClearProperty(stremiobridge.trailer_req,Home)</onunfocus>", patched_includes)

            # Verify unified Home widget XML includes dynamic FenixFlix catalogs (and skipped search-only)
            with open(os.path.join(addons_dir, "skin.nimbus", "xml", "script-nimbus-widget_movies.xml"), "r", encoding="utf-8") as fh:
                home_widgets_xml = fh.read()
            self.assertIn("FenixFlix • Filmes Populares", home_widgets_xml)
            self.assertIn("FenixFlix • Séries Recentes", home_widgets_xml)
            self.assertNotIn("search_only", home_widgets_xml)

            nimbus_settings = os.path.join(userdata_dir, "addon_data", "skin.nimbus", "settings.xml")
            with open(nimbus_settings, "r", encoding="utf-8") as fh:
                nimbus_xml = fh.read()
            self.assertIn('<setting id="tmdbhelper.service" type="bool">false</setting>', nimbus_xml)
            self.assertIn('<setting id="disable.persistentartwork" type="bool">true</setting>', nimbus_xml)
            self.assertIn('<setting id="homemenunoweatherbutton" type="bool">true</setting>', nimbus_xml)
            self.assertIn('<setting id="firsttimerun" type="bool">true</setting>', nimbus_xml)

            with open(anim_path, "r", encoding="utf-8") as fh:
                patched_anim = fh.read()
            self.assertIn('condition="false" pulse="true"', patched_anim)
            self.assertIn('time="220"', patched_anim)
            self.assertIn('<setting id="homemenunocustom1button" type="bool">false</setting>', nimbus_xml)
            self.assertIn('<setting id="homemenunocustom2button" type="bool">false</setting>', nimbus_xml)
            self.assertIn('<setting id="menumovielabel" type="string">Home</setting>', nimbus_xml)
            self.assertIn('<setting id="menutvshowlabel" type="string">Filmes</setting>', nimbus_xml)
            self.assertIn('<setting id="menucustom1label" type="string">Séries</setting>', nimbus_xml)
            self.assertIn('<setting id="menucustom2label" type="string">Continuar Assistindo</setting>', nimbus_xml)
            self.assertIn('<setting id="trailersetting" type="string">2</setting>', nimbus_xml)
            self.assertIn('<setting id="trailersource" type="string">0</setting>', nimbus_xml)
            self.assertIn('<setting id="trailerdelaysecs" type="string">1</setting>', nimbus_xml)
            self.assertIn('<setting id="enable.clearlogo" type="bool">true</setting>', nimbus_xml)
            self.assertIn('<setting id="skin.forcedview.seasons" type="string">Flix</setting>', nimbus_xml)
            self.assertIn('<setting id="skin.forcedview.episodes.inside" type="string">FlixScape</setting>', nimbus_xml)
            self.assertIn('<setting id="skin.forcedview.episodes.outside" type="string">FlixScape</setting>', nimbus_xml)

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

        # Verify LocalMpdServer handles both HEAD (CCurlFile::Stat) and GET instantaneously with Connection: close
        import urllib.request
        srv = trailer_resolver.LocalMpdServer()
        try:
            url = srv.register("YY4__ZDJCnA", mpd)
            head_req = urllib.request.Request(url, method="HEAD")
            with urllib.request.urlopen(head_req, timeout=2) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Content-Type"), "application/dash+xml")
                self.assertEqual(resp.headers.get("Connection"), "close")
                self.assertEqual(resp.read(), b"")
            with urllib.request.urlopen(url, timeout=2) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.read().decode("utf-8"), mpd)
        finally:
            srv.stop()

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
            self.assertIsNone(watch_history.get_cached_catalog(tmp, "https://a.example|movie|top", ttl=-1))
            self.assertEqual(
                watch_history.get_cached_catalog(tmp, "https://a.example|movie|top", ttl=-1, allow_stale=True)[0]["id"],
                "tt1",
            )

            # Next episode queueing in Continue Watching
            queued = watch_history.queue_next_episode(
                tmp,
                {
                    "imdb": "tt0944947",
                    "show_title": "Game of Thrones",
                    "season": 1,
                    "episode": 2,
                    "title": "The Kingsroad",
                    "plot": "Next ep plot",
                    "thumb": "https://img/1x02.jpg",
                },
            )
            self.assertEqual(queued["key"], "series:tt0944947:1:2")
            cw_series = watch_history.get_continue_watching(tmp, "series")
            self.assertEqual(len(cw_series), 1)
            self.assertTrue(cw_series[0]["is_next_episode"])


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
                self.props = {}
                self.info = {}

            def setSubtitles(self, subs):
                self.subtitles = subs

            def setArt(self, art):
                self.art.update(art)

            def setMimeType(self, mime):
                self.mime_type = mime

            def setContentLookup(self, flag):
                self.content_lookup = flag

            def setProperty(self, k, v):
                self.props[k] = v

            def setInfo(self, kind, info):
                self.info = info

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

    def test_series_seasons_episodes_cards_and_catalog_pagination(self):
        fake_modules, _, dir_items, _, _, _, _ = self._build_fake_kodi_modules()
        sample_meta = {
            "name": "Game of Thrones",
            "description": "Sinopse da série",
            "poster": "https://img/poster.jpg",
            "background": "https://img/bg.jpg",
            "logo": "https://img/clearlogo.png",
            "imdbRating": "9.2",
            "genres": ["Drama", "Fantasy"],
            "videos": [
                {"season": 1, "episode": 1, "name": "Winter Is Coming", "overview": "Ep 1 plot", "thumbnail": "https://img/1x01.jpg", "released": "2011-04-17T00:00:00.000Z"},
                {"season": 2, "episode": 1, "name": "The North Remembers", "overview": "Ep 2x1 plot", "thumbnail": "https://img/2x01.jpg", "released": "2012-04-01T00:00:00.000Z"},
            ],
        }

        # 1. Multi-season series -> Season cards
        with patch.dict(sys.modules, fake_modules):
            with patch.object(sys, "argv", ["plugin://plugin.video.stremiobridge/", "7", "?action=series&base_url=https%3A%2F%2Faddon.example&id=tt0944947"]):
                if "default" in sys.modules:
                    del sys.modules["default"]
                import default as router_mod
                with patch.object(stremio, "get_series_meta_enriched", return_value=sample_meta):
                    router_mod.main()

        self.assertEqual(len(dir_items), 2)
        self.assertEqual(dir_items[0]["li"].label, "Temporada 1")
        self.assertIn("action=season", dir_items[0]["url"])
        self.assertEqual(dir_items[0]["li"].art["clearlogo"], "https://img/clearlogo.png")
        self.assertEqual(dir_items[0]["li"].art["fanart"], "https://img/1x01.jpg")

        # 2. Season 1 -> 16:9 Episode preview cards
        dir_items.clear()
        with patch.dict(sys.modules, fake_modules):
            with patch.object(sys, "argv", ["plugin://plugin.video.stremiobridge/", "7", "?action=season&base_url=https%3A%2F%2Faddon.example&id=tt0944947&season=1"]):
                if "default" in sys.modules:
                    del sys.modules["default"]
                import default as router_mod
                with patch.object(stremio, "get_series_meta_enriched", return_value=sample_meta):
                    router_mod.main()

        self.assertEqual(len(dir_items), 1)
        ep_li = dir_items[0]["li"]
        self.assertIn("1x01", ep_li.label)
        self.assertEqual(ep_li.art["landscape"], "https://img/1x01.jpg")
        self.assertEqual(ep_li.art["fanart"], "https://img/1x01.jpg")
        self.assertEqual(ep_li.art["clearlogo"], "https://img/clearlogo.png")
        self.assertEqual(ep_li.info["plot"], "Ep 1 plot")

        # 3. Catalog pagination appends 'Próxima página' when >= 20 items
        dir_items.clear()
        page_metas = [{"id": f"tt00000{i:02d}", "name": f"Filme {i}", "poster": "https://img/p.jpg", "background": "https://img/b.jpg", "logo": "https://img/l.png", "trailer": "plugin://plugin.video.youtube/play/?video_id=12345678901"} for i in range(20)]
        with patch.dict(sys.modules, fake_modules):
            with patch.object(sys, "argv", ["plugin://plugin.video.stremiobridge/", "7", "?action=catalog&base_url=https%3A%2F%2Faddon.example&type=movie&id=pop"]):
                if "default" in sys.modules:
                    del sys.modules["default"]
                import default as router_mod
                with patch.object(stremio, "get_catalog", return_value=page_metas):
                    router_mod.main()

        self.assertEqual(len(dir_items), 21)
        self.assertIn("Próxima página", dir_items[-1]["li"].label)
        self.assertIn("skip=20", dir_items[-1]["url"])

    def test_stream_picker_addon_tabs_filtering_and_xml_valid(self):
        import xml.etree.ElementTree as ET

        sample = [
            {"addon": "FenixFlix", "logo": "https://img/f.png", "url": "https://s/1.mp4"},
            {"addon": "FenixFlix", "logo": "https://img/f.png", "url": "https://s/2.mp4"},
            {"addon": "BestCine", "logo": "https://img/b.png", "url": "https://s/3.mp4"},
        ]
        tabs = stream_picker.build_addon_tabs(sample)
        self.assertEqual([(t[0], t[1], t[2]) for t in tabs], [
            ("", "Todos (3)", 3),
            ("FenixFlix", "FenixFlix (2)", 2),
            ("BestCine", "BestCine (1)", 1),
        ])
        self.assertEqual(tabs[1][3], "https://img/f.png")

        all_entries = stream_picker.filter_streams_by_addon(sample, "")
        self.assertEqual([i for i, _ in all_entries], [0, 1, 2])
        best_entries = stream_picker.filter_streams_by_addon(sample, "BestCine")
        self.assertEqual([i for i, _ in best_entries], [2])

        xml_file = os.path.join(ROOT_DIR, "resources", "skins", "Default", "1080i", "StreamPicker.xml")
        self.assertTrue(os.path.isfile(xml_file))
        root = ET.parse(xml_file).getroot()
        self.assertEqual(root.tag, "window")
        ids = {el.attrib.get("id") for el in root.findall(".//control") if "id" in el.attrib}
        self.assertTrue({"100", "200", "201", "300"}.issubset(ids))

    def test_auto_retry_skips_excluded_urls_and_saves_source_url(self):
        fake_modules, resolved, _, _, _, _, settings_store = self._build_fake_kodi_modules()
        settings_store["auto_play_first"] = "true"
        settings_store["preferred_addon"] = "BestCine"
        settings_store["preferred_quality"] = "1080p"
        settings_store["preferred_language"] = "dublado"

        sample_streams = [
            {
                "addon": "BestCine",
                "logo": "",
                "label": "1080p Dublado #1",
                "display_label": "1080p Dublado #1",
                "display_label2": "BestCine",
                "quality_key": "1080p",
                "audio_key": "dublado",
                "quality_rank": 300,
                "url": "https://bestcine.test/r/server1",
            },
            {
                "addon": "BestCine",
                "logo": "",
                "label": "1080p Dublado #2",
                "display_label": "1080p Dublado #2",
                "display_label2": "BestCine",
                "quality_key": "1080p",
                "audio_key": "dublado",
                "quality_rank": 300,
                "url": "https://bestcine.test/r/server2",
            },
        ]
        probed_urls = []

        def fake_probe(url, timeout=8):
            probed_urls.append(url)
            return {"ok": True, "final_url": "http://64.31.16.117/play/token2", "content_type": "video/mp4", "status": 206, "error": ""}

        saved_pending = {}

        def fake_save_pending(data_dir, rec):
            saved_pending.update(rec)
            return rec

        with patch.dict(sys.modules, fake_modules):
            with patch.object(
                sys,
                "argv",
                [
                    "plugin://plugin.video.stremiobridge/",
                    "9",
                    "?action=play&type=movie&imdb=tt22084616&title=Homem-Aranha&exclude_urls=https%3A%2F%2Fbestcine.test%2Fr%2Fserver1&retry_count=1",
                ],
            ):
                if "default" in sys.modules:
                    del sys.modules["default"]
                import default as router_mod
                with patch.object(router_mod, "_load_addons", return_value=[{"base_url": "https://bestcine.test", "manifest": {"name": "BestCine"}}]):
                    with patch.object(stremio, "gather_streams", return_value=sample_streams):
                        with patch.object(stremio, "gather_subtitles", return_value=[]):
                            with patch.object(stremio, "probe_stream_url", side_effect=fake_probe):
                                with patch.object(watch_history, "set_pending_playback", side_effect=fake_save_pending):
                                    router_mod.main()

        # Server 1 was excluded, so probe skipped it and immediately selected Server 2
        self.assertEqual(probed_urls, ["https://bestcine.test/r/server2"])
        self.assertTrue(resolved["ok"])
        self.assertEqual(saved_pending["source_url"], "https://bestcine.test/r/server2")
        self.assertEqual(saved_pending["retry_count"], 1)
        self.assertIn("https://bestcine.test/r/server1", saved_pending["exclude_urls"])

    def test_intro_skipper_apis_chapters_validation_cache_and_xml(self):
        import xml.etree.ElementTree as ET

        # 1. Parse IntroDB (dict format) & TheIntroDB v4 (list format + null credits end_ms)
        idb = intro_skipper.parse_introdb_response({
            "intro": None,
            "recap": {"start_sec": 0, "end_sec": 35, "confidence": 0.9},
            "outro": {"start_sec": 3631.5, "end_sec": 3699.5, "confidence": 1.0},
        })
        tidb = intro_skipper.parse_theintrodb_response({
            "intro": [{"start_ms": 446150, "end_ms": 545184}],
            "credits": [{"start_ms": 3630331, "end_ms": None}],
        })
        merged = intro_skipper.merge_and_validate_segments([idb, tidb], total_time=3700.0, min_confidence=0.5)
        by_kind = {s["kind"]: s for s in merged}
        self.assertEqual(set(by_kind.keys()), {"recap", "intro", "outro"})
        self.assertEqual(by_kind["recap"]["source"], "introdb")
        self.assertEqual(by_kind["intro"]["source"], "theintrodb")
        self.assertAlmostEqual(by_kind["intro"]["start"], 446.15, places=1)
        self.assertAlmostEqual(by_kind["intro"]["end"], 545.18, places=1)
        self.assertEqual(by_kind["outro"]["source"], "introdb")

        # 2. Embedded chapter detection takes priority over online APIs
        ch_segs = intro_skipper.detect_chapter_segments(
            [
                {"name": "Abertura", "start": 10.0, "end": 95.0},
                {"name": "Episódio", "start": 95.0, "end": 2500.0},
                {"name": "Créditos", "start": 2500.0, "end": 2600.0},
            ],
            total_time=2600.0,
        )
        prioritized = intro_skipper.merge_and_validate_segments([ch_segs, tidb], total_time=2600.0)
        p_by_kind = {s["kind"]: s for s in prioritized}
        self.assertEqual(p_by_kind["intro"]["source"], "chapters")
        self.assertEqual(p_by_kind["intro"]["start"], 10.0)
        self.assertEqual(p_by_kind["outro"]["source"], "chapters")

        # 3. Safety validation rejects low confidence, too-short, too-long, or past-end intros
        bad = [
            {"kind": "intro", "start": 0.0, "end": 2.0, "confidence": 1.0, "source": "x"},
            {"kind": "intro", "start": 0.0, "end": 400.0, "confidence": 1.0, "source": "x"},
            {"kind": "intro", "start": 10.0, "end": 80.0, "confidence": 0.2, "source": "x"},
            {"kind": "intro", "start": 50.0, "end": 118.0, "confidence": 0.9, "source": "x"},
        ]
        self.assertEqual(intro_skipper.merge_and_validate_segments([bad], total_time=120.0, min_confidence=0.5), [])

        # 4. Persistent cache hit avoids network calls
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(intro_skipper, "fetch_introdb", return_value=idb) as m_idb:
                with patch.object(intro_skipper, "fetch_theintrodb", return_value=tidb) as m_tidb:
                    first = intro_skipper.get_segments(tmp, "tt0944947", 1, 1, total_time=3700.0)
                    second = intro_skipper.get_segments(tmp, "tt0944947", 1, 1, total_time=3700.0)
            self.assertEqual(len(first), 3)
            self.assertEqual(first, second)
            self.assertEqual(m_idb.call_count, 1)
            self.assertEqual(m_tidb.call_count, 1)

        # 5. SkipOverlay.xml is valid XML with expected button control id=100
        xml_file = os.path.join(ROOT_DIR, "resources", "skins", "Default", "1080i", "SkipOverlay.xml")
        self.assertTrue(os.path.isfile(xml_file))
        root = ET.parse(xml_file).getroot()
        self.assertEqual(root.tag, "window")
        ids = {el.attrib.get("id") for el in root.findall(".//control") if "id" in el.attrib}
        self.assertTrue({"100", "101"}.issubset(ids))
        self.assertIn("Abertura", skip_overlay.label_for_segment("intro"))


class StremioLinkAuthTests(unittest.TestCase):
    def test_create_and_read_link_code_and_sync_with_auth_key(self):
        with patch.object(
            stremio,
            "_http_json",
            return_value={
                "result": {
                    "success": True,
                    "code": "58NN",
                    "link": "https://link.stremio.com/58NN",
                    "qrcode": "https://link.stremio.com/qr?data=https%3A%2F%2Flink.stremio.com%2F58NN",
                }
            },
        ):
            created = stremio.stremio_create_link_code()
        self.assertEqual(created["code"], "58NN")
        self.assertEqual(created["link"], "https://link.stremio.com/58NN")
        self.assertIn("qr?data=", created["qrcode"])

        # Pending state (error code 101) returns None
        with patch.object(
            stremio,
            "_http_json",
            return_value={"error": {"code": 101, "message": "Invalid or expired token"}},
        ):
            self.assertIsNone(stremio.stremio_read_link_code("58NN"))

        # Authorized state returns authKey and user
        with patch.object(
            stremio,
            "_http_json",
            return_value={
                "result": {
                    "authKey": "fb_auth_key_123",
                    "user": {"email": "fbuser@example.com"},
                }
            },
        ):
            auth = stremio.stremio_read_link_code("58NN")
        self.assertEqual(auth["authKey"], "fb_auth_key_123")
        self.assertEqual(auth["user"]["email"], "fbuser@example.com")

        # Sync addons using authKey alone filters only HTTP/HTTPS URLs
        with patch.object(
            stremio,
            "_http_json",
            return_value={
                "result": {
                    "addons": [
                        {"transportUrl": "https://addon1.example/manifest.json"},
                        {"transportUrl": "stremio://local/manifest.json"},
                        {"transportUrl": "http://127.0.0.1:7000/manifest.json"},
                    ]
                }
            },
        ):
            urls = stremio.stremio_get_addons("fb_auth_key_123")
        self.assertEqual(
            urls,
            [
                "https://addon1.example/manifest.json",
                "http://127.0.0.1:7000/manifest.json",
            ],
        )

    def test_login_and_sync_backwards_compatible(self):
        responses = [
            {"result": {"authKey": "key_abc", "user": {"email": "u@example.com"}}},
            {"result": {"addons": [{"transportUrl": "https://a.test/manifest.json"}]}},
        ]
        with patch.object(stremio, "_http_json", side_effect=responses):
            urls = stremio.stremio_login_and_sync("u@example.com", "secret")
        self.assertEqual(urls, ["https://a.test/manifest.json"])

    def test_link_dialog_xml_and_settings_xml_valid(self):
        import xml.etree.ElementTree as ET

        xml_file = os.path.join(ROOT_DIR, "resources", "skins", "Default", "1080i", "LinkAccountDialog.xml")
        self.assertTrue(os.path.isfile(xml_file))
        root = ET.parse(xml_file).getroot()
        self.assertEqual(root.tag, "window")
        ids = {el.attrib.get("id") for el in root.findall(".//control") if "id" in el.attrib}
        self.assertIn("100", ids)

        settings_file = os.path.join(ROOT_DIR, "resources", "settings.xml")
        s_root = ET.parse(settings_file).getroot()
        setting_ids = {el.attrib.get("id") for el in s_root.findall(".//setting") if "id" in el.attrib}
        self.assertTrue(
            {"stremio_auth_key", "stremio_connected_account", "link_stremio_btn", "paste_authkey_btn", "disconnect_stremio_btn", "open_web_config"}.issubset(
                setting_ids
            )
        )

    def test_web_config_server_and_xml(self):
        import urllib.error
        import urllib.request
        import xml.etree.ElementTree as ET
        from resources.lib import web_config

        xml_file = os.path.join(ROOT_DIR, "resources", "skins", "Default", "1080i", "WebConfigDialog.xml")
        self.assertTrue(os.path.isfile(xml_file))
        root = ET.parse(xml_file).getroot()
        self.assertEqual(root.tag, "window")
        ids = {el.attrib.get("id") for el in root.findall(".//control") if "id" in el.attrib}
        self.assertIn("100", ids)

        saved = {}
        callbacks = {
            "get_state": lambda: {
                "auth_key": "k1",
                "connected_account": "fb@example.com",
                "synced_addons": ["https://a.test/manifest.json"],
                "addon_url_1": "https://m.test/manifest.json",
                "auto_play_first": "true",
            },
            "save_settings": lambda data: saved.update(data) or "OK",
            "sync_now": lambda: "1 addon(s)",
            "set_authkey": lambda k: f"set:{k}",
            "disconnect": lambda: None,
            "link_start": lambda: {"code": "ABCD", "link": "https://link.stremio.com/ABCD"},
            "link_poll": lambda c: {"authorized": False},
            "set_status_hook": lambda fn: None,
        }
        srv = web_config.WebConfigServer(callbacks, host="127.0.0.1", port=0, token="tok123", public_ip="127.0.0.1")
        srv.start()
        try:
            # Missing/wrong token is rejected with 403
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(f"http://127.0.0.1:{srv.port}/?t=wrong")
            self.assertEqual(ctx.exception.code, 403)

            # Valid token serves HTML page with current state
            with urllib.request.urlopen(srv.url) as resp:
                html_body = resp.read().decode("utf-8")
            self.assertIn("fb@example.com", html_body)
            self.assertIn("https://m.test/manifest.json", html_body)

            # POST /api/save persists settings via callback
            req = urllib.request.Request(
                f"http://127.0.0.1:{srv.port}/api/save?t=tok123",
                data=json.dumps({"addon_url_1": "https://new.test/manifest.json", "auto_play_first": "false"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req) as resp:
                res_json = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(res_json["ok"])
            self.assertEqual(saved["addon_url_1"], "https://new.test/manifest.json")
            self.assertEqual(saved["auto_play_first"], "false")
        finally:
            srv.stop()


if __name__ == "__main__":
    unittest.main(verbosity=2)
