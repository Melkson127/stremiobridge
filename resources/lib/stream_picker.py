# -*- coding: utf-8 -*-
"""Custom Kodi WindowXMLDialog stream picker with interactive addon filter badges."""

import os

from resources.lib import stremio

BADGE_LIST_ID = 100
STREAM_LIST_ID = 200
CLOSE_BTN_ID = 300

ACTION_MOVE_LEFT = 1
ACTION_MOVE_RIGHT = 2
ACTION_PREVIOUS_MENU = 10
ACTION_NAV_BACK = 92


def build_addon_tabs(streams):
    """Build ordered addon filter badge descriptors: [(addon_key, label, count, logo), ...]."""
    counts = {}
    logos = {}
    order = []
    for st in streams or []:
        addon_name = stremio.clean_display_text(st.get("addon") or "Addon")
        if addon_name not in counts:
            counts[addon_name] = 0
            logos[addon_name] = (st.get("logo") or "").strip()
            order.append(addon_name)
        counts[addon_name] += 1

    tabs = [("", f"Todos ({len(streams or [])})", len(streams or []), "")]
    for name in order:
        tabs.append((name, f"{name} ({counts[name]})", counts[name], logos[name]))
    return tabs


def filter_streams_by_addon(streams, active_addon=""):
    """Return [(original_index, stream_dict), ...] matching active_addon (or all when empty)."""
    target = stremio.clean_display_text(active_addon or "").lower()
    out = []
    for idx, st in enumerate(streams or []):
        if not target:
            out.append((idx, st))
            continue
        addon_clean = stremio.clean_display_text(st.get("addon") or "Addon").lower()
        if addon_clean == target:
            out.append((idx, st))
    return out


def _fallback_select(streams, title=""):
    """Fallback to Kodi's standard detailed select dialog when WindowXMLDialog is unavailable."""
    import xbmcgui

    heading = f"Fontes disponíveis ({len(streams)}) • {title}" if title else f"Selecionar fonte ({len(streams)})"
    dialog_items = []
    for st in streams:
        label1 = st.get("display_label") or st.get("label") or "Stream"
        label2 = st.get("display_label2") or st.get("addon") or ""
        try:
            item = xbmcgui.ListItem(label=label1, label2=label2)
        except TypeError:
            item = xbmcgui.ListItem(label1)
        logo = (st.get("logo") or "").strip() or "DefaultVideo.png"
        if hasattr(item, "setArt"):
            item.setArt({"icon": logo, "thumb": logo})
        dialog_items.append(item)

    dlg = xbmcgui.Dialog()
    try:
        idx = dlg.select(heading, dialog_items, useDetails=True)
    except TypeError:
        idx = dlg.select(heading, [st.get("label") or "Stream" for st in streams])
    return idx, ""


def pick_stream(streams, title="", poster="", fanart="", addon_path="", initial_addon=""):
    """Open the custom StreamPicker modal with addon filter badges, falling back to Dialog.select if needed.

    Returns (selected_original_index, active_addon).
    """
    import xbmcgui

    xml_path = os.path.join(addon_path, "resources", "skins", "Default", "1080i", "StreamPicker.xml") if addon_path else ""
    if not hasattr(xbmcgui, "WindowXMLDialog") or not xml_path or not os.path.isfile(xml_path):
        return _fallback_select(streams, title=title)

    class _StreamPickerDialog(xbmcgui.WindowXMLDialog):
        def __init__(self, *args, **kwargs):
            self._streams = kwargs.pop("streams", [])
            self._title = kwargs.pop("title", "")
            self._poster = kwargs.pop("poster", "")
            self._fanart = kwargs.pop("fanart", "")
            self._tabs = build_addon_tabs(self._streams)
            valid_keys = {t[0] for t in self._tabs}
            init_addon = kwargs.pop("initial_addon", "")
            self.active_addon = init_addon if init_addon in valid_keys else ""
            self.selected_index = -1
            self._visible_entries = []
            super().__init__(*args, **kwargs)

        def onInit(self):  # noqa: N802
            self.setProperty("picker.title", self._title or "Selecionar Fonte")
            self.setProperty("picker.poster", self._poster or "")
            self.setProperty("picker.fanart", self._fanart or "")
            self._render_badges()
            self._render_streams()
            try:
                self.setFocusId(STREAM_LIST_ID)
            except Exception:
                pass

        def _active_tab_position(self):
            for i, (key, _, _, _) in enumerate(self._tabs):
                if key == self.active_addon:
                    return i
            return 0

        def _render_badges(self):
            ctrl = self.getControl(BADGE_LIST_ID)
            ctrl.reset()
            items = []
            for key, label, _, logo in self._tabs:
                li = xbmcgui.ListItem(label=label)
                li.setProperty("addon_key", key)
                li.setProperty("active", "true" if key == self.active_addon else "false")
                if logo:
                    li.setArt({"thumb": logo, "icon": logo})
                items.append(li)
            ctrl.addItems(items)
            try:
                ctrl.selectItem(self._active_tab_position())
            except Exception:
                pass

        def _render_streams(self):
            self._visible_entries = filter_streams_by_addon(self._streams, self.active_addon)
            filter_label = self.active_addon or "Todos os addons"
            self.setProperty(
                "picker.subtitle",
                f"{len(self._visible_entries)} fonte(s)  •  Addon: {filter_label}",
            )
            ctrl = self.getControl(STREAM_LIST_ID)
            ctrl.reset()
            items = []
            for _, st in self._visible_entries:
                label1 = st.get("display_label") or st.get("label") or "Stream"
                label2 = st.get("display_label2") or st.get("addon") or ""
                li = xbmcgui.ListItem(label=label1, label2=label2)
                logo = (st.get("logo") or "").strip() or "DefaultVideo.png"
                li.setArt({"thumb": logo, "icon": logo})
                items.append(li)
            ctrl.addItems(items)

        def _select_tab_by_index(self, tab_idx):
            if not self._tabs:
                return
            tab_idx = tab_idx % len(self._tabs)
            new_key = self._tabs[tab_idx][0]
            if new_key == self.active_addon:
                return
            self.active_addon = new_key
            self._render_badges()
            self._render_streams()

        def onClick(self, control_id):  # noqa: N802
            if control_id == CLOSE_BTN_ID:
                self.selected_index = -1
                self.close()
                return
            if control_id == BADGE_LIST_ID:
                pos = self.getControl(BADGE_LIST_ID).getSelectedPosition()
                if 0 <= pos < len(self._tabs):
                    self._select_tab_by_index(pos)
                try:
                    self.setFocusId(STREAM_LIST_ID)
                except Exception:
                    pass
                return
            if control_id == STREAM_LIST_ID:
                pos = self.getControl(STREAM_LIST_ID).getSelectedPosition()
                if 0 <= pos < len(self._visible_entries):
                    self.selected_index = self._visible_entries[pos][0]
                    self.close()

        def onAction(self, action):  # noqa: N802
            aid = action.getId()
            if aid in (ACTION_PREVIOUS_MENU, ACTION_NAV_BACK):
                self.selected_index = -1
                self.close()
                return

            focus_id = self.getFocusId()
            if aid in (ACTION_MOVE_LEFT, ACTION_MOVE_RIGHT):
                if focus_id == BADGE_LIST_ID:
                    pos = self.getControl(BADGE_LIST_ID).getSelectedPosition()
                    if 0 <= pos < len(self._tabs):
                        self._select_tab_by_index(pos)
                    return
                if focus_id == STREAM_LIST_ID and len(self._tabs) > 1:
                    delta = -1 if aid == ACTION_MOVE_LEFT else 1
                    self._select_tab_by_index(self._active_tab_position() + delta)
                    return

    dlg = _StreamPickerDialog(
        "StreamPicker.xml",
        addon_path,
        "Default",
        "1080i",
        streams=streams,
        title=title,
        poster=poster,
        fanart=fanart,
        initial_addon=initial_addon,
    )
    dlg.doModal()
    idx = dlg.selected_index
    active_addon = dlg.active_addon
    del dlg
    return idx, active_addon
