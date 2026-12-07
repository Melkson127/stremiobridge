# -*- coding: utf-8 -*-
"""Startup service: Nimbus + TMDb + YouTube auto-setup, loading feedback, and Continue Watching monitor."""

import time

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from resources.lib import setup_wizard, watch_history

LOADING_TITLE_PROP = "stremiobridge.loading_title"
LOADING_TS_PROP = "stremiobridge.loading_ts"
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
        self.resumed = False
        self.switched_fullscreen = False
        self.loading_dlg = None
        self.loading_title = ""
        self.loading_started = 0.0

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
        """Show a smooth background progress bar while Kodi's VideoPlayer demuxes/buffers the stream."""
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

        # If Kodi is already playing video fullscreen, dismiss immediately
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

        # Smooth progress curve (10% -> 92% over ~30s) with elapsed seconds counter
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
        # Accept pending playback initiated within the last 120 seconds
        if time.time() - float(pending.get("started_at") or 0) > 120:
            watch_history.clear_pending_playback(self.data_dir)
            return
        self.active_item = pending
        self.last_time = float(pending.get("resume_time") or 0)
        self.last_total = float(pending.get("total_time") or 0)
        self.last_save = time.time()
        self.resumed = False
        self.switched_fullscreen = False
        watch_history.clear_pending_playback(self.data_dir)

    def _ensure_fullscreen_video(self):
        """Dismiss any lingering busy/trailer state and bring VideoPlayer to fullscreen."""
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

        # Guarantee Nimbus does not trap our movie in background trailer mode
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

    monitor = xbmc.Monitor()
    tracker = _PlaybackTracker(_get_data_dir())
    while not monitor.abortRequested():
        is_loading = tracker.poll()
        wait_secs = 0.5 if is_loading else 1.0
        if monitor.waitForAbort(wait_secs):
            break
    tracker._clear_loading_overlay()


if __name__ == "__main__":
    main()
