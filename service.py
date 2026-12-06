# -*- coding: utf-8 -*-
"""Startup service to run first-time Nimbus + TMDb Helper setup."""

import xbmc
import xbmcaddon

from resources.lib import setup_wizard


def main():
    addon = xbmcaddon.Addon()
    if addon.getSetting("auto_setup_nimbus") == "true" and addon.getSetting("setup_done") != "true":
        try:
            setup_wizard.run_full_setup()
            addon.setSetting("setup_done", "true")
        except Exception as exc:
            xbmc.log(f"[plugin.video.stremiobridge] auto setup failed: {exc}", xbmc.LOGERROR)


if __name__ == "__main__":
    main()
