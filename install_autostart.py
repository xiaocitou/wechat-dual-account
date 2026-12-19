# -*- coding: utf-8 -*-
"""Install/remove HKCU Run entries for logon auto-start.

Usage:
  python install_autostart.py install
  python install_autostart.py uninstall
"""
import os
import subprocess
import sys
import winreg

from common import ROOT, ConfigError, load_config, pythonw

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
PREFIX = "WeChatDualAccount_"
ENTRIES = {
    "Auto": ["wechat_dual.py", "boot", "--login"],
    "IconsGuard": ["wechat_icons_guard.py", "run"],
    "TrayGuard": ["wechat_tray_guard.py", "run"],
}


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("install", "uninstall"):
        print(__doc__)
        sys.exit(2)
    action = sys.argv[1]
    try:
        cfg = load_config()
    except ConfigError as e:
        raise SystemExit("CONFIG ERROR: %s" % e)

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        for name, tail in ENTRIES.items():
            value_name = PREFIX + name
            if action == "install":
                parts = [pythonw(cfg), os.path.join(ROOT, tail[0])] + tail[1:]
                cmd = subprocess.list2cmdline(parts)
                winreg.SetValueEx(key, value_name, 0, winreg.REG_SZ, cmd)
                print("SET", value_name, "=", cmd)
            else:
                try:
                    winreg.DeleteValue(key, value_name)
                    print("DEL", value_name)
                except FileNotFoundError:
                    print("absent", value_name)


if __name__ == "__main__":
    main()
