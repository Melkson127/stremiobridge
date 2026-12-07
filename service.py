# -*- coding: utf-8 -*-
"""Startup service: Nimbus + TMDb + YouTube auto-setup, async zero-freeze trailers, loading feedback, and Continue Watching."""

import os
import threading
import time
from urllib.parse import urlencode

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from resources.lib import setup_wizard, trailer_resolver, watch_history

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
        self.trailers_dir = os.path.join(data_dir, "trailers")
        self.active_item = None
        self.last_time = 0.0
        self.last_total = 0.0
        self.last_save = 0.0
        self.resumed = False
        self.switched_fullscreen = False
        self.loading_dlg = None
        self.loading_title = ""
        self.loading_started = 0.0
        self._trailer_seq = 0
        self._trailer_lock = threading.Lock()
        self._playing_trailer = False
        self._mpd_server = trailer_resolver.LocalMpdServer()

    def shutdown(self):
        self._clear_loading_overlay()
        self._mpd_server.stop()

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

    def _poll_trailer_request(self):
        """Dispatch Nimbus Home trailer requests asynchronously so UI navigation never freezes."""
        try:
            win = xbmcgui.Window(10000)
            raw_url = (win.getProperty(TRAILER_REQ_PROP) or "").strip()
        except Exception:
            return

        if not raw_url:
            return

        try:
            win.clearProperty(TRAILER_REQ_PROP)
        except Exception:
            pass

        if self.isPlaying() or self.loading_title:
            return
        if xbmc.getCondVisibility("Window.IsVisible(DialogSelect.xml) | Window.IsVisible(DialogConfirm.xml) | Window.IsActive(fullscreenvideo)"):
            return

        with self._trailer_lock:
            self._trailer_seq += 1
            seq = self._trailer_seq

        t = threading.Thread(target=self._resolve_and_play_trailer, args=(seq, raw_url), daemon=True)
        t.start()

    def _resolve_and_play_trailer(self, seq, raw_url):
        """Resolve YouTube trailer in background (~0.25s) and start windowed playback without blocking UI."""
        vid = trailer_resolver.extract_youtube_id(raw_url)
        entry = None
        if vid:
            try:
                entry = trailer_resolver.resolve_mpd_xml(vid, timeout=5)
            except Exception as exc:
                xbmc.log(f"[plugin.video.stremiobridge] fast trailer resolve warning: {exc}", xbmc.LOGWARNING)

        # Verify user did not scroll away, open a menu, or start a real movie while resolving
        with self._trailer_lock:
            if seq != self._trailer_seq:
                return
        try:
            win = xbmcgui.Window(10000)
            if win.getProperty(LOADING_TITLE_PROP):
                return
        except Exception:
            pass
        if self.isPlaying():
            return
        if xbmc.getCondVisibility(
            "Window.IsVisible(DialogSelect.xml) | Window.IsVisible(DialogConfirm.xml) | "
            "Window.IsActive(fullscreenvideo) | ControlGroup(9000).HasFocus"
        ):
            return

        focused_trailer = (xbmc.getInfoLabel("ListItem.Trailer") or "").strip()
        if focused_trailer and focused_trailer != raw_url:
            return

        self._playing_trailer = True
        xbmc.executebuiltin("Skin.SetString(TrailerPlaying, true)")

        if entry and entry.get("mpd_xml"):
            mpd_url = self._mpd_server.register(vid, entry["mpd_xml"])
            li = xbmcgui.ListItem(path=mpd_url)
            li.setProperty("inputstream", "inputstream.adaptive")
            li.setProperty(
                "inputstream.adaptive.stream_headers",
                urlencode({"User-Agent": entry["user_agent"]}),
            )
            li.setMimeType("application/dash+xml")
            li.setContentLookup(False)
            xbmc.log(f"[plugin.video.stremiobridge] playing fast DASH trailer: {vid} via {mpd_url}", xbmc.LOGINFO)
            self.play(mpd_url, li, windowed=True)
        else:
            # Clean fallback to YouTube addon if direct DASH resolution unavailable
            xbmc.executebuiltin(f"PlayMedia({raw_url},1,noresume)")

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
        self._playing_trailer = False
        self.last_time = float(pending.get("resume_time") or 0)
        self.last_total = float(pending.get("total_time") or 0)
        self.last_save = time.time()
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
        if resume_target > 10 and not self.resumed:
            try:
                cur = self.getTime()
                tot = self.getTotalTime()
                if tot > resume_target + 15 and cur < 10:
                    self.seekTime(float(resume_target))
                self.resumed = True
            except Exception:
                pass

    def poll(self):
        self._poll_trailer_request()
        is_loading = self._poll_loading_overlay()
        if not self.isPlayingVideo():
            return is_loading
        if not self.active_item:
            self._attach_pending_if_available()
        if not self.active_item:
            return is_loading
        if not self.switched_fullscreen:
            self._ensure_fullscreen_video()
        try:
            self.last_time = self.getTime()
            self.last_total = self.getTotalTime()
        except Exception:
            return is_loading
        self._enrich_from_player()
        now = time.time()
        if now - self.last_save >= 5.0 and self.last_total > 0:
            watch_history.update_progress(self.data_dir, self.active_item, self.last_time, self.last_total)
            self.last_save = now
        return is_loading

    def _flush_stop(self, ended=False):
        self._clear_loading_overlay()
        if self._playing_trailer and not self.active_item:
            self._playing_trailer = False
            try:
                xbmc.executebuiltin("Skin.Reset(TrailerPlaying)")
            except Exception:
                pass
            return

        if not self.active_item:
            return
        try:
            if ended:
                watch_history.remove_item(self.data_dir, self.active_item["key"])
            elif self.last_total > 0 or self.last_time > 0:
                watch_history.update_progress(self.data_dir, self.active_item, self.last_time, self.last_total)
        except Exception as exc:
            xbmc.log(f"[plugin.video.stremiobridge] watch_history flush error: {exc}", xbmc.LOGWARNING)
        self.active_item = None
        self.last_time = 0.0
        self.last_total = 0.0
        self.resumed = False
        self.switched_fullscreen = False

    def onPlayBackPaused(self):  # noqa: N802
        if self.active_item and self.last_total > 0:
            watch_history.update_progress(self.data_dir, self.active_item, self.last_time, self.last_total)
            self.last_save = time.time()

    def onPlayBackError(self):  # noqa: N802
        self._flush_stop(ended=False)

    def onPlayBackStopped(self):  # noqa: N802
        self._flush_stop(ended=False)

    def onPlayBackEnded(self):  # noqa: N802
        self._flush_stop(ended=True)


def main():
    addon = xbmcaddon.Addon()
    if addon.getSetting("auto_setup_nimbus") == "true" and addon.getSetting("setup_done") != "true":
        try:
            setup_wizard.run_full_setup()
            addon.setSetting("setup_done", "true")
        except Exception as exc:
            xbmc.log(f"[plugin.video.stremiobridge] auto setup failed: {exc}", xbmc.LOGERROR)
    else:
        # Quietly keep Nimbus Timers.xml (TV series + async trailers) and YouTube settings upgraded
        try:
            addons_dir = xbmcvfs.translatePath("special://home/addons/")
            userdata_dir = xbmcvfs.translatePath("special://profile/")
            setup_wizard.patch_nimbus_trailer_timer(addons_dir)
            setup_wizard.configure_youtube(userdata_dir)
        except Exception:
            pass

    monitor = xbmc.Monitor()
    tracker = _PlaybackTracker(_get_data_dir())
    while not monitor.abortRequested():
        is_loading = tracker.poll()
        wait_secs = 0.25 if not is_loading else 0.5
        if monitor.waitForAbort(wait_secs):
            break
    tracker.shutdown()


if __name__ == "__main__":
    main()
