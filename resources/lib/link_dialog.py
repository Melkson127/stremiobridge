# -*- coding: utf-8 -*-
"""QR Code / Link Code pairing dialog for Stremio account authentication."""

import os
import threading
import time

CANCEL_BTN_ID = 100
ACTION_PREVIOUS_MENU = 10
ACTION_NAV_BACK = 92


def _format_remaining(seconds):
    secs = max(0, int(seconds))
    mins, rem = divmod(secs, 60)
    return f"{mins:02d}:{rem:02d}"


def prompt_link_code_auth(addon_path, create_fn, read_fn, timeout_sec=180, poll_interval=2.5):
    """Display pairing code / QR code and poll until authorized, cancelled, or expired.

    Returns dict {"authKey": ..., "user": ...} on success, or None if cancelled/timed out.
    """
    info = create_fn()
    code = info["code"]
    link_url = info["link"]
    qr_url = info.get("qrcode") or ""

    xml_path = (
        os.path.join(addon_path, "resources", "skins", "Default", "1080i", "LinkAccountDialog.xml")
        if addon_path
        else ""
    )

    try:
        import xbmcgui
    except Exception:
        return None

    if hasattr(xbmcgui, "WindowXMLDialog") and xml_path and os.path.isfile(xml_path):
        return _run_xml_dialog(
            xbmcgui,
            addon_path,
            code,
            link_url,
            qr_url,
            read_fn,
            timeout_sec=timeout_sec,
            poll_interval=poll_interval,
        )

    return _run_progress_fallback(
        xbmcgui,
        code,
        link_url,
        read_fn,
        timeout_sec=timeout_sec,
        poll_interval=poll_interval,
    )


def _run_xml_dialog(xbmcgui, addon_path, code, link_url, qr_url, read_fn, timeout_sec, poll_interval):
    stop_event = threading.Event()
    result_holder = {"auth": None, "error": None}

    class _LinkDialog(xbmcgui.WindowXMLDialog):
        def __init__(self, *args, **kwargs):
            self._thread = None
            super().__init__(*args, **kwargs)

        def onInit(self):  # noqa: N802
            self.setProperty("link.code", code)
            self.setProperty("link.url", link_url)
            self.setProperty("link.qrcode", qr_url)
            self.setProperty("link.status", f"Aguardando autorização... ({_format_remaining(timeout_sec)})")
            try:
                self.setFocusId(CANCEL_BTN_ID)
            except Exception:
                pass
            self._thread = threading.Thread(target=self._poll_loop, daemon=True)
            self._thread.start()

        def _poll_loop(self):
            deadline = time.monotonic() + timeout_sec
            while not stop_event.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.setProperty("link.status", "Código expirado. Tente novamente.")
                    stop_event.set()
                    self.close()
                    return

                self.setProperty("link.status", f"Aguardando autorização... ({_format_remaining(remaining)})")
                try:
                    auth = read_fn(code)
                except Exception as exc:
                    result_holder["error"] = exc
                    stop_event.set()
                    self.close()
                    return

                if auth and auth.get("authKey"):
                    result_holder["auth"] = auth
                    self.setProperty("link.status", "Conta autorizada! Sincronizando addons...")
                    stop_event.set()
                    self.close()
                    return

                stop_event.wait(poll_interval)

        def onClick(self, control_id):  # noqa: N802
            if control_id == CANCEL_BTN_ID:
                stop_event.set()
                self.close()

        def onAction(self, action):  # noqa: N802
            if action.getId() in (ACTION_PREVIOUS_MENU, ACTION_NAV_BACK):
                stop_event.set()
                self.close()
                return
            super().onAction(action)

    dlg = _LinkDialog("LinkAccountDialog.xml", addon_path, "Default", "1080i")
    dlg.doModal()
    stop_event.set()
    del dlg

    if result_holder["error"] is not None:
        raise result_holder["error"]
    return result_holder["auth"]


def _run_progress_fallback(xbmcgui, code, link_url, read_fn, timeout_sec, poll_interval):
    progress = xbmcgui.DialogProgress()
    progress.create(
        "Conectar Conta Stremio",
        f"Acesse no celular ou PC: [B]{link_url}[/B]\nCódigo: [B]{code}[/B]\nEntre com Facebook, Google ou E-mail e aguarde...",
    )
    deadline = time.monotonic() + timeout_sec
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or progress.iscanceled():
                return None
            pct = int(max(0, min(100, ((timeout_sec - remaining) / float(timeout_sec)) * 100)))
            progress.update(
                pct,
                f"Acesse: [B]{link_url}[/B]\nCódigo: [B]{code}[/B]\nAguardando autorização... ({_format_remaining(remaining)})",
            )
            auth = read_fn(code)
            if auth and auth.get("authKey"):
                return auth
            time.sleep(poll_interval)
    finally:
        try:
            progress.close()
        except Exception:
            pass
