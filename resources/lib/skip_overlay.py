# -*- coding: utf-8 -*-
"""Non-intrusive fullscreen skip button overlay (Skip Intro / Recap / Next Episode)."""

import os
import threading

SKIP_BTN_ID = 100

ACTION_PREVIOUS_MENU = 10
ACTION_SHOW_INFO = 11
ACTION_PAUSE = 12
ACTION_STOP = 13
ACTION_SHOW_OSD = 24
ACTION_PLAYER_PLAY = 79
ACTION_VOLUME_UP = 88
ACTION_VOLUME_DOWN = 89
ACTION_MUTE = 91
ACTION_NAV_BACK = 92
ACTION_CONTEXT_MENU = 117
ACTION_PLAYER_PLAYPAUSE = 229

SEGMENT_LABELS = {
    "intro": "Pular Abertura  »",
    "recap": "Pular Resumo  »",
    "outro": "Próximo Episódio  »",
}


def label_for_segment(kind):
    return SEGMENT_LABELS.get(kind, "Pular  »")


class SkipOverlayHandle:
    """Thread-safe controller for an active SkipOverlay WindowXMLDialog."""

    def __init__(self, kind, addon_path, label="", hint="Enter pular  •  Voltar ocultar", on_skip=None, on_dismiss=None):
        self.kind = kind
        self._addon_path = addon_path
        self._label = label or label_for_segment(kind)
        self._hint = hint
        self._on_skip = on_skip
        self._on_dismiss = on_dismiss
        self._lock = threading.Lock()
        self._dlg = None
        self._closed = False
        self._thread = None

    @property
    def is_open(self):
        with self._lock:
            return (not self._closed) and self._dlg is not None

    def show_async(self):
        """Launch the overlay dialog on a daemon thread so service.py keeps polling."""
        xml_path = (
            os.path.join(self._addon_path, "resources", "skins", "Default", "1080i", "SkipOverlay.xml")
            if self._addon_path
            else ""
        )
        try:
            import xbmcgui
        except Exception:
            return False

        if not hasattr(xbmcgui, "WindowXMLDialog") or not xml_path or not os.path.isfile(xml_path):
            return False

        self._thread = threading.Thread(target=self._run_modal, daemon=True)
        self._thread.start()
        return True

    def _run_modal(self):
        import xbmc
        import xbmcgui

        handle = self

        class _SkipDialog(xbmcgui.WindowXMLDialog):
            def __init__(self, *args, **kwargs):
                self._acted = False
                super().__init__(*args, **kwargs)

            def onInit(self):  # noqa: N802
                self.setProperty("skip.label", handle._label)
                self.setProperty("skip.hint", handle._hint)
                try:
                    self.setFocusId(SKIP_BTN_ID)
                except Exception:
                    pass

            def onClick(self, control_id):  # noqa: N802
                if control_id == SKIP_BTN_ID and not self._acted:
                    self._acted = True
                    self.close()
                    if handle._on_skip:
                        try:
                            handle._on_skip(handle.kind)
                        except Exception:
                            pass

            def onAction(self, action):  # noqa: N802
                aid = action.getId()
                if aid in (ACTION_PREVIOUS_MENU, ACTION_NAV_BACK):
                    if not self._acted:
                        self._acted = True
                        if handle._on_dismiss:
                            try:
                                handle._on_dismiss(handle.kind)
                            except Exception:
                                pass
                    self.close()
                    return
                if aid in (ACTION_PAUSE, ACTION_PLAYER_PLAY, ACTION_PLAYER_PLAYPAUSE):
                    try:
                        xbmc.executebuiltin("PlayerControl(Play)")
                    except Exception:
                        pass
                    return
                if aid == ACTION_STOP:
                    self._acted = True
                    self.close()
                    try:
                        xbmc.executebuiltin("PlayerControl(Stop)")
                    except Exception:
                        pass
                    return
                if aid == ACTION_VOLUME_UP:
                    try:
                        xbmc.executebuiltin("Action(VolumeUp)")
                    except Exception:
                        pass
                    return
                if aid == ACTION_VOLUME_DOWN:
                    try:
                        xbmc.executebuiltin("Action(VolumeDown)")
                    except Exception:
                        pass
                    return
                if aid == ACTION_MUTE:
                    try:
                        xbmc.executebuiltin("Mute")
                    except Exception:
                        pass
                    return
                if aid in (ACTION_SHOW_OSD, ACTION_SHOW_INFO, ACTION_CONTEXT_MENU):
                    self.close()
                    if aid == ACTION_SHOW_OSD:
                        try:
                            xbmc.executebuiltin("ActivateWindow(videoosd)")
                        except Exception:
                            pass
                    return

        with self._lock:
            if self._closed:
                return
            dlg = _SkipDialog("SkipOverlay.xml", self._addon_path, "Default", "1080i")
            self._dlg = dlg

        try:
            dlg.doModal()
        finally:
            with self._lock:
                self._dlg = None
                self._closed = True
            del dlg

    def close(self):
        with self._lock:
            self._closed = True
            dlg = self._dlg
        if dlg is not None:
            try:
                dlg.close()
            except Exception:
                pass
