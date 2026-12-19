# -*- coding: utf-8 -*-
"""Taskbar window icon/title guard for WeChat dual instances.

WeChat 4.x paints its notification-area icons itself, so tray icons are handled
separately by wechat_tray_guard.py.  For normal top-level windows, WM_SETICON and
SetWindowText work across processes and reliably distinguish the two accounts.

Each configured exe name gets its own colored icon and title.
"""
import os
import sys
import time

import psutil
import win32api
import win32con
import win32error
import win32event
import win32gui
import win32process

from common import ROOT, ConfigError, load_config, log

MUTEX_NAME = "WeChatDualAccount_IconsGuard"


def proc_name(pid):
    try:
        return (psutil.Process(pid).name() or "").lower()
    except Exception:
        return ""


def load_bind(cfg):
    return {
        os.path.basename(a["exe"]).lower(): (a["icon"], a["title"])
        for a in cfg["accounts"]
    }


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    try:
        cfg = load_config()
    except ConfigError as e:
        print("CONFIG ERROR:", e)
        sys.exit(2)
    bind = load_bind(cfg)

    mutex = win32event.CreateMutex(None, True, MUTEX_NAME)
    if win32api.GetLastError() == win32error.ERROR_ALREADY_EXISTS:
        sys.exit(0)

    icons = {}

    def get_icon(path):
        if path not in icons:
            icons[path] = win32gui.LoadImage(
                0, path, win32con.IMAGE_ICON, 32, 32, win32con.LR_LOADFROMFILE
            )
        return icons[path]

    def apply_once():
        applied = 0

        def cb(hwnd, _):
            nonlocal applied
            if not win32gui.IsWindowVisible(hwnd):
                return True
            cls = win32gui.GetClassName(hwnd)
            if cls not in ("Qt51514QWindowIcon", "mmui::LoginWindow"):
                return True
            current = win32gui.GetWindowText(hwnd)
            if current not in ("微信",) and not current.startswith(("微信·", "微信-")):
                return True
            try:
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                name = proc_name(pid)
            except Exception:
                return True
            if name not in bind:
                return True
            icon_path, title = bind[name]
            hicon = get_icon(icon_path)
            if hicon:
                win32gui.SendMessage(hwnd, win32con.WM_SETICON, 0, hicon)  # small
                win32gui.SendMessage(hwnd, win32con.WM_SETICON, 1, hicon)  # big
            if current != title:
                win32gui.SetWindowText(hwnd, title)
            applied += 1
            return True

        win32gui.EnumWindows(cb, None)
        return applied

    if cmd == "once":
        print("applied", apply_once())
        return

    started = time.time()
    while True:
        try:
            apply_once()
        except Exception as e:
            log(cfg, "guards.log", "icons guard error: %r" % e)
        # Faster refresh right after boot, then a low-frequency safety pass.
        time.sleep(0.8 if time.time() - started < 40 else 3.0)


if __name__ == "__main__":
    main()
