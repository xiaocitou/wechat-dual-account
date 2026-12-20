# -*- coding: utf-8 -*-
"""Taskbar window icon + title guard for WeChat dual instances.

WeChat 4.x paints its notification-area icons itself (see wechat_tray_guard.py).
For normal top-level windows this guard applies each account's colored icon and
title via cross-process WM_SETICON / WM_SETTEXT, so taskbar buttons and Alt-Tab
are clearly distinguishable even when both accounts show the same avatar.

Usage:
  pythonw wechat_icons_guard.py run    # background loop (started by boot/autostart)
  python  wechat_icons_guard.py once   # apply once and exit
"""
import ctypes
import ctypes.wintypes as wt
import os
import sys
import time

import psutil
import win32con
import win32event
import win32gui
import win32process
import winerror

from common import ConfigError, load_config, log

MUTEX_NAME = "WeChatDualAccount_IconsGuard"
WM_SETTEXT = 0x000C
SMTO_ABORTIFHUNG = 0x0002
SM_CXICON = 11
SM_CXSMICON = 49

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.SendMessageTimeoutW.argtypes = [
    wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_void_p,
    wt.UINT, wt.UINT, ctypes.POINTER(ctypes.c_size_t),
]
user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t


def send_msg(hwnd, msg, wparam, lparam_ptr):
    result = ctypes.c_size_t()
    ok = user32.SendMessageTimeoutW(
        hwnd, msg, wparam, lparam_ptr, SMTO_ABORTIFHUNG, 1000, ctypes.byref(result)
    )
    return ok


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


def is_wechat_window_class(cls):
    return (cls.startswith("Qt") and cls.endswith("QWindowIcon")) or cls.startswith("mmui::")


def title_allowed(current):
    return current in ("微信", "WeChat") or current.startswith(("微信-", "微信·", "WeChat-"))


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    try:
        cfg = load_config()
    except ConfigError as e:
        print("CONFIG ERROR:", e)
        sys.exit(2)

    if cmd != "run":
        print("applied", apply_once(cfg, {}, None))
        return

    mutex = None
    try:
        mutex = win32event.CreateMutex(None, True, MUTEX_NAME)
        if ctypes.get_last_error() == winerror.ERROR_ALREADY_EXISTS:
            return
    except Exception:
        pass
    started = time.time()
    icons = {}
    last_err = [0.0]
    while True:
        try:
            apply_once(cfg, icons, None)
        except Exception as e:
            now = time.time()
            if now - last_err[0] > 30:
                last_err[0] = now
                log(cfg, "guards.log", "icons guard error: %r" % (e,))
        time.sleep(0.8 if time.time() - started < 45 else 3.0)


def apply_once(cfg, icons, _unused):
    bind = load_bind(cfg)
    small = max(16, user32.GetSystemMetrics(SM_CXSMICON))
    big = max(32, user32.GetSystemMetrics(SM_CXICON))
    applied = 0

    def get_icon(path, size):
        key = (path, size)
        if key not in icons:
            if not os.path.isfile(path):
                return 0
            try:
                icons[key] = int(win32gui.LoadImage(
                    0, path, win32con.IMAGE_ICON, size, size, win32con.LR_LOADFROMFILE
                ) or 0)
            except Exception:
                icons[key] = 0
        return icons[key]

    def cb(hwnd, _):
        nonlocal applied
        if not win32gui.IsWindowVisible(hwnd):
            return True
        try:
            cls = win32gui.GetClassName(hwnd)
        except Exception:
            return True
        if not is_wechat_window_class(cls):
            return True
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            name = proc_name(pid)
        except Exception:
            return True
        if name not in bind:
            return True
        icon_path, title = bind[name]
        h_small = get_icon(icon_path, small)
        h_big = get_icon(icon_path, big)
        changed = False
        if h_small:
            send_msg(hwnd, win32con.WM_SETICON, 0, ctypes.c_void_p(h_small))
            changed = True
        if h_big:
            send_msg(hwnd, win32con.WM_SETICON, 1, ctypes.c_void_p(h_big))
            changed = True
        try:
            current = win32gui.GetWindowText(hwnd)
        except Exception:
            current = ""
        if title_allowed(current) and current != title:
            buf = ctypes.create_unicode_buffer(title)
            if send_msg(hwnd, WM_SETTEXT, 0, ctypes.cast(buf, ctypes.c_void_p)):
                changed = True
        if changed:
            applied += 1
        return True

    win32gui.EnumWindows(cb, None)
    return applied


if __name__ == "__main__":
    main()
