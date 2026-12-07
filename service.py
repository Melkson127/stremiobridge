# -*- coding: utf-8 -*-
"""Lightweight startup service: Nimbus + TMDb + YouTube auto-setup, loading feedback, Next Episode, and Continue Watching."""

import threading
import time
from urllib.parse import quote, urlencode

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from resources.lib import intro_skipper, setup_wizard, skip_overlay, stremio, trailer_resolver, watch_history

LOADING_TITLE_PROP = "stremiobridge.loading_title"
LOADING_TS_PROP = "stremiobridge.loading_ts"
TRAILER_REQ_PROP = "stremiobridge.trailer_req"
LOADING_MAX_SECS = 45.0


def _get_data_dir():
    return xbmcvfs.translatePath("special://profile/addon_data/plugin.video.stremiobridge/")


class _PlaybackTracker(xbmc.Player):
    def __init__(self, data_dir):
        super().__init__()
        self.data_dir = data_dir
        self.active_item = None
        self.last_time = 0.0
        self.last_total = 0.0
        self.last_save = 0.0
        self.play_started_wall = 0.0
        self.resumed = False
        self.switched_fullscreen = False
        self.loading_dlg = None
        self.loading_title = ""
        self.loading_started = 0.0
        self._trailer_lock = threading.Lock()
        self._trailer_token = 0
        self._last_trailer_req = ""
        self._playing_trailer = False
        self._skip_lock = threading.Lock()
        self._skip_session_id = 0
        self._skip_started_key = ""
        self._skip_segments = []
        self._handled_skip_kinds = set()
        self._skip_overlay = None
        self._skip_overlay_start = 0.0
        self._skip_overlay_end = 0.0
        self._next_ep_cache = None

    def shutdown(self):
        with self._trailer_lock:
            self._trailer_token += 1
        self._reset_skip_state()
        self._clear_loading_overlay()

    def _close_skip_overlay(self):
        with self._skip_lock:
            ov = self._skip_overlay
            self._skip_overlay = None
            self._skip_overlay_start = 0.0
            self._skip_overlay_end = 0.0
        if ov is not None:
            try:
                ov.close()
            except Exception:
                pass

    def _reset_skip_state(self):
        self._close_skip_overlay()
        with self._skip_lock:
            self._skip_session_id += 1
            self._skip_started_key = ""
            self._skip_segments = []
            self._handled_skip_kinds = set()
            self._next_ep_cache = None

    def _get_skip_settings(self):
        try:
            addon = xbmcaddon.Addon()
            mode = (addon.getSetting("skip_intro_mode") or "button").strip().lower()
            if mode not in ("button", "auto", "off"):
                mode = "button"
            recap_on = addon.getSetting("skip_recap_enabled") != "false"
            credits_on = addon.getSetting("skip_credits_next_ep") != "false"
            raw_ms = addon.getSetting("skip_intro_safety_ms")
            safety_secs = max(0.0, min(3.0, float(raw_ms) / 1000.0)) if raw_ms else 0.5
            return mode, recap_on, credits_on, safety_secs
        except Exception:
            return "button", True, True, 0.5

    def _start_skip_lookup(self, item, total_time=0.0):
        mode, _, credits_on, _ = self._get_skip_settings()
        self._reset_skip_state()
        if mode == "off" or not item:
            return
        if item.get("media_type") != "series":
            return
        imdb_id = (item.get("imdb") or "").strip()
        season = item.get("season")
        episode = item.get("episode")
        if not imdb_id or season is None or episode is None:
            return

        with self._skip_lock:
            session_id = self._skip_session_id
            self._skip_started_key = str(item.get("key") or "")

        base_url = item.get("base_url") or ""

        def _worker():
            try:
                segs = intro_skipper.get_segments(
                    self.data_dir,
                    imdb_id,
                    season,
                    episode,
                    total_time=total_time,
                    timeout=4,
                )
            except Exception as exc:
                xbmc.log(f"[plugin.video.stremiobridge] Skip lookup error: {exc}", xbmc.LOGWARNING)
                return

            next_ep = None
            if credits_on and any(s.get("kind") == "outro" for s in segs):
                try:
                    next_ep = stremio.find_next_episode(imdb_id, season, episode, base_url=base_url, timeout=5)
                except Exception:
                    next_ep = None

            with self._skip_lock:
                if session_id != self._skip_session_id:
                    return
                self._skip_segments = segs
                self._next_ep_cache = next_ep

            if segs:
                desc = ", ".join(f"{s['kind']} {s['start']:.0f}-{s['end']:.0f}s ({s['source']})" for s in segs)
                xbmc.log(
                    f"[plugin.video.stremiobridge] Skip segments loaded ({imdb_id} S{int(season):02d}E{int(episode):02d}): {desc}",
                    xbmc.LOGINFO,
                )

        threading.Thread(target=_worker, daemon=True).start()

    def _play_next_episode_now(self, next_ep):
        if not next_ep:
            return
        try:
            watch_history.queue_next_episode(self.data_dir, next_ep)
        except Exception:
            pass
        ep_code = f"{int(next_ep['season'])}x{int(next_ep['episode']):02d}"
        show_name = next_ep.get("show_title") or ""
        ep_title = next_ep.get("title") or ep_code
        qs = urlencode({
            k: v for k, v in (
                ("action", "play"),
                ("type", "series"),
                ("imdb", next_ep["imdb"]),
                ("season", next_ep["season"]),
                ("episode", next_ep["episode"]),
                ("title", ep_title),
                ("showname", show_name),
                ("year", next_ep.get("year") or ""),
                ("poster", next_ep.get("poster") or ""),
                ("fanart", next_ep.get("fanart") or ""),
                ("base_url", next_ep.get("base_url") or ""),
            )
            if v not in (None, "")
        })
        xbmc.executebuiltin(f"PlayMedia(plugin://plugin.video.stremiobridge/?{qs})")

    def _poll_skip_segments(self):
        with self._skip_lock:
            segs = list(self._skip_segments)
            handled = set(self._handled_skip_kinds)
            ov = self._skip_overlay
            ov_start = self._skip_overlay_start
            ov_end = self._skip_overlay_end
            next_ep = self._next_ep_cache

        if not segs:
            if ov is not None:
                self._close_skip_overlay()
            return

        cur = float(self.last_time or 0.0)
        try:
            in_fullscreen = xbmc.getCondVisibility("Window.IsActive(fullscreenvideo)")
            osd_open = xbmc.getCondVisibility("Window.IsVisible(videoosd) | Window.IsVisible(DialogSeekBar.xml)")
        except Exception:
            in_fullscreen = True
            osd_open = False

        if ov is not None:
            if (not ov.is_open) or (not in_fullscreen) or osd_open or cur < (ov_start - 2.0) or cur >= (ov_end - 1.0):
                self._close_skip_overlay()
            return

        mode, recap_on, credits_on, safety_secs = self._get_skip_settings()
        if mode == "off" or not in_fullscreen or osd_open:
            return

        for seg in segs:
            kind = seg["kind"]
            if kind in handled:
                continue
            if kind == "recap" and not recap_on:
                continue
            if kind == "outro" and (not credits_on or not next_ep):
                continue

            start = float(seg["start"])
            end = float(seg["end"])
            if not (start <= cur < end - 1.5):
                continue

            if mode == "auto" and kind in ("intro", "recap"):
                target = max(start, end - safety_secs)
                with self._skip_lock:
                    self._handled_skip_kinds.add(kind)
                try:
                    self.seekTime(target)
                    msg = "Abertura pulada" if kind == "intro" else "Resumo pulado"
                    xbmcgui.Dialog().notification("Stremio Bridge", msg, xbmcgui.NOTIFICATION_INFO, 2500)
                except Exception as exc:
                    xbmc.log(f"[plugin.video.stremiobridge] Auto skip error: {exc}", xbmc.LOGWARNING)
                return

            # Button mode (also used for outro -> Next Episode)
            try:
                addon_path = xbmcaddon.Addon().getAddonInfo("path") or ""
            except Exception:
                addon_path = ""

            def _make_callbacks(seg_kind, seg_start, seg_end, ep_obj):
                def _on_skip(_k):
                    with self._skip_lock:
                        self._handled_skip_kinds.add(seg_kind)
                        self._skip_overlay = None
                    if seg_kind == "outro" and ep_obj:
                        self._play_next_episode_now(ep_obj)
                    else:
                        target = max(seg_start, seg_end - safety_secs)
                        try:
                            self.seekTime(target)
                            toast = "Pulando abertura..." if seg_kind == "intro" else "Pulando resumo..."
                            xbmcgui.Dialog().notification("Stremio Bridge", toast, xbmcgui.NOTIFICATION_INFO, 2000)
                        except Exception:
                            pass

                def _on_dismiss(_k):
                    with self._skip_lock:
                        self._handled_skip_kinds.add(seg_kind)
                        self._skip_overlay = None

                return _on_skip, _on_dismiss

            on_skip, on_dismiss = _make_callbacks(kind, start, end, next_ep)
            label = skip_overlay.label_for_segment(kind)
            if kind == "outro" and next_ep:
                label = f"Próximo ({int(next_ep['season'])}x{int(next_ep['episode']):02d})  »"

            handle = skip_overlay.SkipOverlayHandle(
                kind=kind,
                addon_path=addon_path,
                label=label,
                on_skip=on_skip,
                on_dismiss=on_dismiss,
            )
            if handle.show_async():
                with self._skip_lock:
                    self._skip_overlay = handle
                    self._skip_overlay_start = start
                    self._skip_overlay_end = end
            return

    def _poll_trailer_request(self):
        """Consume Nimbus's async trailer trigger without blocking Kodi's UI thread."""
        try:
            win = xbmcgui.Window(10000)
            req = (win.getProperty(TRAILER_REQ_PROP) or "").strip()
        except Exception:
            return False

        if not req:
            self._last_trailer_req = ""
            return False

        # Clear immediately so the same trigger is consumed once
        try:
            win.clearProperty(TRAILER_REQ_PROP)
        except Exception:
            pass

        vid = trailer_resolver.extract_youtube_id(req)
        if not vid:
            return False

        if self.isPlaying() or self.loading_title:
            return False

        with self._trailer_lock:
            self._trailer_token += 1
            token = self._trailer_token
            self._last_trailer_req = vid

        threading.Thread(
            target=self._resolve_and_play_trailer,
            args=(token, vid),
            daemon=True,
        ).start()
        return True

    def _can_still_play_trailer(self, token, vid):
        with self._trailer_lock:
            if token != self._trailer_token:
                return False
        if self.isPlaying() or self.loading_title:
            return False
        try:
            if xbmcgui.Window(10000).getProperty(LOADING_TITLE_PROP):
                return False
            if xbmc.getCondVisibility(
                "Player.HasMedia | Window.IsActive(fullscreenvideo) | "
                "Window.IsVisible(StreamPicker.xml) | Window.IsVisible(DialogSelect.xml) | "
                "Window.IsVisible(DialogConfirm.xml) | Window.IsVisible(DialogBusy.xml)"
            ):
                return False
            if not xbmc.getCondVisibility(
                "ControlGroup(2000).HasFocus | Control.HasFocus(50) | Control.HasFocus(51) | "
                "Control.HasFocus(54) | Control.HasFocus(55) | Control.HasFocus(56)"
            ):
                return False
            focused_vid = trailer_resolver.extract_youtube_id(xbmc.getInfoLabel("ListItem.Trailer"))
            if focused_vid != vid:
                return False
        except Exception:
            return False
        return True

    def _resolve_and_play_trailer(self, token, vid):
        """Resolve direct Google HTTPS HLS manifest in background thread (zero local server / zero 403 / zero UI freeze)."""
        try:
            res = trailer_resolver.resolve_direct_hls(vid, timeout=5)
        except Exception as exc:
            xbmc.log(f"[plugin.video.stremiobridge] Async trailer resolve error ({vid}): {exc}", xbmc.LOGWARNING)
            return

        if not res or res.get("unplayable") or not res.get("url"):
            return

        if not self._can_still_play_trailer(token, vid):
            return

        hls_url = res["url"]
        ua = quote(res.get("user_agent") or "Mozilla/5.0", safe="")
        li = xbmcgui.ListItem(path=hls_url)
        li.setProperty("IsPlayable", "true")
        li.setProperty("inputstream", "inputstream.adaptive")
        li.setProperty("inputstream.adaptive.stream_headers", f"User-Agent={ua}")
        li.setProperty("inputstream.adaptive.manifest_headers", f"User-Agent={ua}")
        if hasattr(li, "setMimeType"):
            li.setMimeType("application/vnd.apple.mpegurl")
        if hasattr(li, "setContentLookup"):
            li.setContentLookup(False)

        if not self._can_still_play_trailer(token, vid):
            return

        try:
            self._playing_trailer = True
            xbmc.executebuiltin("Skin.SetString(TrailerPlaying, true)")
            self.play(hls_url, li, windowed=True)
        except Exception as exc:
            self._playing_trailer = False
            xbmc.executebuiltin("Skin.Reset(TrailerPlaying)")
            xbmc.log(f"[plugin.video.stremiobridge] Async trailer play error ({vid}): {exc}", xbmc.LOGWARNING)

    def _clear_loading_overlay(self):
        try:
            win = xbmcgui.Window(10000)
            win.clearProperty(LOADING_TITLE_PROP)
            win.clearProperty(LOADING_TS_PROP)
        except Exception:
            pass
        if self.loading_dlg is not None:
            try:
                self.loading_dlg.close()
            except Exception:
                pass
            self.loading_dlg = None
        self.loading_title = ""
        self.loading_started = 0.0

    def _poll_loading_overlay(self):
        """Show a smooth background progress bar while Kodi's VideoPlayer demuxes/buffers a real movie/episode."""
        try:
            win = xbmcgui.Window(10000)
            title = (win.getProperty(LOADING_TITLE_PROP) or "").strip()
            raw_ts = (win.getProperty(LOADING_TS_PROP) or "").strip()
        except Exception:
            return False

        if not title:
            if self.loading_dlg is not None:
                self._clear_loading_overlay()
            return False

        if self.isPlayingVideo():
            self._clear_loading_overlay()
            return False

        now = time.time()
        try:
            started = float(raw_ts) if raw_ts else now
        except ValueError:
            started = now
        elapsed = max(0.0, now - started)

        if elapsed > LOADING_MAX_SECS:
            self._clear_loading_overlay()
            return False

        if self.loading_dlg is None or title != self.loading_title:
            if self.loading_dlg is not None:
                try:
                    self.loading_dlg.close()
                except Exception:
                    pass
            try:
                self.loading_dlg = xbmcgui.DialogProgressBG()
                self.loading_dlg.create(
                    f"Carregando: {title}",
                    "Conectando ao servidor e preparando o player...",
                )
            except Exception:
                self.loading_dlg = None
                return False
            self.loading_title = title
            self.loading_started = started

        pct = min(92, int(10 + (elapsed / 30.0) * 82))
        secs = int(elapsed)
        if secs < 4:
            msg = "Conectando ao servidor de vídeo..."
        elif secs < 12:
            msg = f"Carregando buffer do vídeo ({secs}s)..."
        else:
            msg = f"Preparando reprodução em alta qualidade ({secs}s)..."
        try:
            self.loading_dlg.update(pct, f"Carregando: {title}", msg)
        except Exception:
            pass
        return True

    def _attach_pending_if_available(self):
        pending = watch_history.get_pending_playback(self.data_dir)
        if not pending:
            return
        if time.time() - float(pending.get("started_at") or 0) > 120:
            watch_history.clear_pending_playback(self.data_dir)
            return
        self.active_item = pending
        self.last_time = float(pending.get("resume_time") or 0)
        self.last_total = float(pending.get("total_time") or 0)
        self.last_save = time.time()
        self.play_started_wall = time.time()
        self.resumed = False
        self.switched_fullscreen = False
        watch_history.clear_pending_playback(self.data_dir)

    def _ensure_fullscreen_video(self):
        """Dismiss any lingering busy/trailer state and bring VideoPlayer to fullscreen for real movies/episodes."""
        if self.switched_fullscreen:
            return
        try:
            xbmc.executebuiltin("Skin.Reset(TrailerPlaying)")
            xbmc.executebuiltin("Dialog.Close(busydialog,true)")
            xbmc.executebuiltin("Dialog.Close(busydialognocancel,true)")
            if not xbmc.getCondVisibility("Window.IsActive(fullscreenvideo)"):
                xbmc.executebuiltin("ActivateWindow(fullscreenvideo)")
            self.switched_fullscreen = True
            xbmc.log("[plugin.video.stremiobridge] switched player to fullscreenvideo", xbmc.LOGINFO)
        except Exception as exc:
            xbmc.log(f"[plugin.video.stremiobridge] fullscreen switch warning: {exc}", xbmc.LOGWARNING)

    def _enrich_from_player(self):
        if not self.active_item:
            return
        if not self.active_item.get("poster"):
            poster = xbmc.getInfoLabel("Player.Art(poster)") or xbmc.getInfoLabel("Player.Art(thumb)")
            if poster:
                self.active_item["poster"] = poster
        if not self.active_item.get("fanart"):
            fanart = xbmc.getInfoLabel("Player.Art(fanart)")
            if fanart:
                self.active_item["fanart"] = fanart
        if not self.active_item.get("title") or self.active_item.get("title") == "Sem título":
            title = xbmc.getInfoLabel("VideoPlayer.Title")
            if title:
                self.active_item["title"] = title

    def onAVStarted(self):  # noqa: N802
        self._clear_loading_overlay()
        self._attach_pending_if_available()
        if not self.active_item:
            return

        self._ensure_fullscreen_video()
        self._enrich_from_player()
        resume_target = int(self.active_item.get("resume_time") or 0)
        tot = 0.0
        try:
            tot = float(self.getTotalTime() or 0.0)
        except Exception:
            tot = 0.0
        if resume_target > 10 and not self.resumed:
            try:
                cur = self.getTime()
                if tot > resume_target + 15 and cur < 10:
                    self.seekTime(float(resume_target))
                self.resumed = True
            except Exception:
                pass
        self._start_skip_lookup(self.active_item, total_time=tot)

    def poll(self):
        is_loading = self._poll_loading_overlay()
        if not self.isPlayingVideo():
            return is_loading, False
        if not self.active_item:
            self._attach_pending_if_available()
        if not self.active_item:
            return is_loading, True
        if not self.switched_fullscreen:
            self._ensure_fullscreen_video()
        try:
            self.last_time = self.getTime()
            self.last_total = self.getTotalTime()
        except Exception:
            return is_loading, True
        if self.active_item and self._skip_started_key != str(self.active_item.get("key") or ""):
            self._start_skip_lookup(self.active_item, total_time=self.last_total)
        self._enrich_from_player()
        self._poll_skip_segments()
        now = time.time()
        if now - self.last_save >= 5.0 and self.last_total > 0:
            watch_history.update_progress(self.data_dir, self.active_item, self.last_time, self.last_total)
            self.last_save = now
        return is_loading, True

    def _handle_next_episode(self, completed_item, prompt_play=False):
        """Find the next episode, add it to Continue Watching, and optionally prompt to play now."""
        imdb_id = (completed_item.get("imdb") or "").strip()
        season = completed_item.get("season")
        episode = completed_item.get("episode")
        if not imdb_id or season is None or episode is None:
            return
        try:
            next_ep = stremio.find_next_episode(
                imdb_id,
                season,
                episode,
                base_url=completed_item.get("base_url") or "",
                timeout=6,
            )
        except Exception as exc:
            xbmc.log(f"[plugin.video.stremiobridge] next episode lookup error: {exc}", xbmc.LOGWARNING)
            return
        if not next_ep:
            return

        try:
            watch_history.queue_next_episode(self.data_dir, next_ep)
        except Exception as exc:
            xbmc.log(f"[plugin.video.stremiobridge] queue_next_episode error: {exc}", xbmc.LOGWARNING)

        if not prompt_play or self.isPlaying():
            return

        ep_code = f"{int(next_ep['season'])}x{int(next_ep['episode']):02d}"
        show_name = next_ep.get("show_title") or completed_item.get("show_title") or ""
        ep_title = next_ep.get("title") or ep_code
        msg = f"[B]{show_name}[/B]\n{ep_code} • {ep_title}\n\nDeseja reproduzir o próximo episódio agora?"
        try:
            dlg = xbmcgui.Dialog()
            try:
                play_now = dlg.yesno(
                    "Próximo Episódio",
                    msg,
                    nolabel="Depois",
                    yeslabel="Reproduzir agora",
                    autoclose=12000,
                )
            except TypeError:
                play_now = dlg.yesno("Próximo Episódio", msg)
        except Exception:
            play_now = False

        if play_now and not self.isPlaying():
            qs = urlencode({
                k: v for k, v in (
                    ("action", "play"),
                    ("type", "series"),
                    ("imdb", next_ep["imdb"]),
                    ("season", next_ep["season"]),
                    ("episode", next_ep["episode"]),
                    ("title", ep_title),
                    ("showname", show_name),
                    ("year", next_ep.get("year") or ""),
                    ("poster", next_ep.get("poster") or ""),
                    ("fanart", next_ep.get("fanart") or ""),
                    ("base_url", next_ep.get("base_url") or ""),
                )
                if v not in (None, "")
            })
            xbmc.executebuiltin(f"PlayMedia(plugin://plugin.video.stremiobridge/?{qs})")

    def _offer_error_recovery(self, failed_item, auto_retry=False):
        """Recover from mid-playback / demuxer failure: auto-try next preferred source or reopen StreamPicker."""
        imdb_id = (failed_item.get("imdb") or "").strip()
        if not imdb_id:
            return
        try:
            xbmc.executebuiltin("Dialog.Close(okdialog,true)")
        except Exception:
            pass
        time.sleep(0.5)
        if self.isPlaying():
            return

        title = failed_item.get("title") or failed_item.get("show_title") or imdb_id
        prev_excluded = list(failed_item.get("exclude_urls") or [])
        failed_src = (failed_item.get("source_url") or failed_item.get("stream_url") or "").strip()
        if failed_src and failed_src not in prev_excluded:
            prev_excluded.append(failed_src)
        retry_count = int(failed_item.get("retry_count") or 0)

        if auto_retry and retry_count < 2:
            try:
                xbmcgui.Dialog().notification(
                    "Stremio Bridge",
                    f"Servidor falhou • Tentando próxima fonte ({retry_count + 2}/3)...",
                    xbmcgui.NOTIFICATION_WARNING,
                    3500,
                )
            except Exception:
                pass
            qs = urlencode({
                k: v for k, v in (
                    ("action", "play"),
                    ("type", failed_item.get("media_type") or "movie"),
                    ("imdb", imdb_id),
                    ("season", failed_item.get("season")),
                    ("episode", failed_item.get("episode")),
                    ("title", failed_item.get("title") or ""),
                    ("showname", failed_item.get("show_title") or ""),
                    ("year", failed_item.get("year") or ""),
                    ("poster", failed_item.get("poster") or ""),
                    ("fanart", failed_item.get("fanart") or ""),
                    ("base_url", failed_item.get("base_url") or ""),
                    ("exclude_urls", "||".join(prev_excluded)),
                    ("retry_count", str(retry_count + 1)),
                )
                if v not in (None, "")
            })
            xbmc.executebuiltin(f"PlayMedia(plugin://plugin.video.stremiobridge/?{qs})")
            return

        try:
            dlg = xbmcgui.Dialog()
            try:
                retry = dlg.yesno(
                    "Erro na Reprodução",
                    f"O servidor de [B]{title}[/B] falhou durante a reprodução.\n\nDeseja abrir a listagem para escolher outra fonte?",
                    nolabel="Fechar",
                    yeslabel="Escolher outra fonte",
                    autoclose=15000,
                )
            except TypeError:
                retry = dlg.yesno("Erro na Reprodução", f"Falha ao reproduzir {title}. Escolher outra fonte?")
        except Exception:
            retry = False

        if retry and not self.isPlaying():
            qs = urlencode({
                k: v for k, v in (
                    ("action", "play"),
                    ("type", failed_item.get("media_type") or "movie"),
                    ("imdb", imdb_id),
                    ("season", failed_item.get("season")),
                    ("episode", failed_item.get("episode")),
                    ("title", failed_item.get("title") or ""),
                    ("showname", failed_item.get("show_title") or ""),
                    ("year", failed_item.get("year") or ""),
                    ("poster", failed_item.get("poster") or ""),
                    ("fanart", failed_item.get("fanart") or ""),
                    ("base_url", failed_item.get("base_url") or ""),
                    ("force_list", "1"),
                    ("exclude_urls", "||".join(prev_excluded)),
                )
                if v not in (None, "")
            })
            xbmc.executebuiltin(f"PlayMedia(plugin://plugin.video.stremiobridge/?{qs})")

    def _flush_stop(self, ended=False, errored=False):
        self._reset_skip_state()
        self._clear_loading_overlay()
        if not self.active_item:
            # Catch demuxer/open failures that fire onPlayBackError BEFORE onAVStarted attached pending_playback
            if errored or ended:
                pending = watch_history.get_pending_playback(self.data_dir)
                if pending and (time.time() - float(pending.get("started_at") or 0) < 60):
                    self.active_item = pending
                    self.play_started_wall = float(pending.get("started_at") or time.time())
                    watch_history.clear_pending_playback(self.data_dir)
                    errored = True
                    ended = False
            if not self.active_item:
                if self._playing_trailer:
                    self._playing_trailer = False
                    try:
                        xbmc.executebuiltin("Skin.Reset(TrailerPlaying)")
                    except Exception:
                        pass
                return

        finished_item = dict(self.active_item)
        wall_elapsed = (time.time() - self.play_started_wall) if self.play_started_wall else 999.0
        # Premature EOF (e.g. HTTP 406 / dropped proxy socket < 15s into a movie/episode) is a server error, NOT completion
        if ended and not errored and wall_elapsed < 15.0 and self.last_time < 30.0 and (self.last_total == 0 or self.last_total >= 120):
            xbmc.log(
                f"[plugin.video.stremiobridge] Premature playback EOF ({wall_elapsed:.1f}s) treated as server error",
                xbmc.LOGWARNING,
            )
            errored = True
            ended = False

        pct = (self.last_time / self.last_total * 100.0) if self.last_total > 0 else 0.0
        completed = (not errored) and (ended or (self.last_total >= 60 and pct >= watch_history.COMPLETE_PERCENT_THRESHOLD))

        try:
            if completed:
                watch_history.remove_item(self.data_dir, finished_item["key"])
            elif not errored and (self.last_total > 0 or self.last_time > 0):
                watch_history.update_progress(self.data_dir, finished_item, self.last_time, self.last_total)
        except Exception as exc:
            xbmc.log(f"[plugin.video.stremiobridge] watch_history flush error: {exc}", xbmc.LOGWARNING)

        self.active_item = None
        self.last_time = 0.0
        self.last_total = 0.0
        self.play_started_wall = 0.0
        self.resumed = False
        self.switched_fullscreen = False

        try:
            addon = xbmcaddon.Addon()
            auto_next = addon.getSetting("auto_next_episode") != "false"
            err_recovery = addon.getSetting("playback_error_recovery") != "false"
            auto_play = addon.getSetting("auto_play_first") == "true"
        except Exception:
            auto_next = True
            err_recovery = True
            auto_play = False

        if errored and err_recovery:
            threading.Thread(
                target=self._offer_error_recovery,
                args=(finished_item, auto_play),
                daemon=True,
            ).start()
        elif completed and auto_next and finished_item.get("media_type") == "series":
            threading.Thread(
                target=self._handle_next_episode,
                args=(finished_item, ended),
                daemon=True,
            ).start()

    def onPlayBackPaused(self):  # noqa: N802
        if self.active_item and self.last_total > 0:
            watch_history.update_progress(self.data_dir, self.active_item, self.last_time, self.last_total)
            self.last_save = time.time()

    def onPlayBackError(self):  # noqa: N802
        self._flush_stop(ended=False, errored=True)

    def onPlayBackStopped(self):  # noqa: N802
        self._flush_stop(ended=False, errored=False)

    def onPlayBackEnded(self):  # noqa: N802
        self._flush_stop(ended=True, errored=False)


def main():
    addon = xbmcaddon.Addon()
    if addon.getSetting("auto_setup_nimbus") == "true" and addon.getSetting("setup_done") != "true":
        try:
            setup_wizard.run_full_setup()
            addon.setSetting("setup_done", "true")
        except Exception as exc:
            xbmc.log(f"[plugin.video.stremiobridge] auto setup failed: {exc}", xbmc.LOGERROR)
    else:
        try:
            addons_dir = xbmcvfs.translatePath("special://home/addons/")
            userdata_dir = xbmcvfs.translatePath("special://profile/")
            setup_wizard.patch_nimbus_trailer_timer(addons_dir)
            setup_wizard.patch_nimbus_performance(addons_dir)
            setup_wizard.configure_youtube(userdata_dir)
            setup_wizard.configure_tmdb_helper(userdata_dir)
            setup_wizard.configure_kodi_performance(userdata_dir)
            setup_wizard.apply_nimbus_card_views(userdata_dir)
        except Exception:
            pass

    # Pre-warm YouTube IOS_HLS visitorData in background so the very first trailer resolves fast
    threading.Thread(target=trailer_resolver.warm_visitor_data, args=(5,), daemon=True).start()
    try:
        xbmcgui.Window(10000).setProperty("stremiobridge.ready", "true")
    except Exception:
        pass

    monitor = xbmc.Monitor()
    tracker = _PlaybackTracker(_get_data_dir())
    while not monitor.abortRequested():
        tracker._poll_trailer_request()
        is_loading, is_playing = tracker.poll()
        if is_playing:
            wait_secs = 0.5
        elif is_loading:
            wait_secs = 0.3
        else:
            wait_secs = 0.15
        if monitor.waitForAbort(wait_secs):
            break
    tracker.shutdown()


if __name__ == "__main__":
    main()
