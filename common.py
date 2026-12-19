# -*- coding: utf-8 -*-
"""Shared config and Windows helpers for wechat-dual-account."""
import ctypes
import ctypes.wintypes as wt
import json
import os
import shutil
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = os.path.join(ROOT, "config.json")


class ConfigError(RuntimeError):
    pass


def config_path():
    return os.environ.get("WECHAT_DUAL_CONFIG") or DEFAULT_CONFIG


def _resolve(base, value):
    if not value:
        return value
    value = os.path.expandvars(os.path.expanduser(value))
    if not os.path.isabs(value):
        value = os.path.join(base, value)
    return os.path.normpath(value)


def load_config():
    path = config_path()
    if not os.path.isfile(path):
        raise ConfigError(
            "Config not found: %s\nCopy config.example.json to config.json and edit it first." % path
        )
    with open(path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    base = os.path.dirname(os.path.abspath(path))

    for key in ("wechat_dir", "data_dir"):
        if not cfg.get(key):
            raise ConfigError("Missing config field: " + key)
        cfg[key] = _resolve(base, cfg[key])

    state_dir = cfg.get("state_dir") or "state"
    cfg["state_dir"] = _resolve(base, state_dir)

    cfg["shortcut_dir"] = _resolve(base, cfg.get("shortcut_dir") or os.path.join("~", "Desktop"))

    accounts = cfg.get("accounts")
    if not isinstance(accounts, list) or len(accounts) != 2:
        raise ConfigError("config.accounts must contain exactly two account objects")
    keys = set()
    for i, acc in enumerate(accounts):
        for field in ("key", "exe", "wxid", "title", "icon"):
            if not acc.get(field):
                raise ConfigError("accounts[%d] missing field: %s" % (i, field))
        key = acc["key"]
        if key in keys:
            raise ConfigError("duplicate account key: " + key)
        keys.add(key)
        acc["exe"] = _resolve(cfg["wechat_dir"], acc["exe"])
        acc["icon"] = _resolve(base, acc["icon"])
        if acc.get("tray_icon"):
            acc["tray_icon"] = _resolve(base, acc["tray_icon"])
        acc.setdefault("uid", i + 1)
        acc.setdefault("label", acc["title"])
        acc.setdefault("tray_tip", acc["title"])
        acc.setdefault("shortcut_name", "WeChat-%s.lnk" % key)
    return cfg


def pythonw(cfg):
    p = cfg.get("pythonw")
    if p:
        p = _resolve(os.path.dirname(config_path()), p)
        if os.path.isfile(p):
            return p
    found = shutil.which("pythonw.exe")
    if found:
        return found
    return sys.executable


def log_path(cfg, name):
    d = os.path.join(cfg["state_dir"], "logs")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, name)


def log(cfg, name, message):
    try:
        with open(log_path(cfg, name), "a", encoding="utf-8") as f:
            f.write(time.strftime("%m-%d %H:%M:%S ") + message + "\n")
    except Exception:
        pass


def user_idle_seconds():
    """Seconds since the last keyboard/mouse input (read-only query)."""
    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]

    li = LASTINPUTINFO()
    li.cbSize = ctypes.sizeof(li)
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    if not user32.GetLastInputInfo(ctypes.byref(li)):
        return 9999.0
    kernel32.GetTickCount.restype = wt.DWORD
    tick = kernel32.GetTickCount()
    return ((tick - li.dwTime) & 0xFFFFFFFF) / 1000.0
