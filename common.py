# -*- coding: utf-8 -*-
"""Shared configuration and small Windows helpers for wechat-dual-account."""
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import shutil
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = os.path.join(ROOT, "config.json")
WXID_RE = re.compile(r"(wxid_[0-9A-Za-z]+)")
PLACEHOLDER_WXID = ("REPLACE", "YOUR_", "AAAA", "BBBB")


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


def desktop_dir():
    """Real Desktop folder (handles OneDrive / known-folder redirection)."""
    try:
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf) == 0 and buf.value:
            return buf.value
    except Exception:
        pass
    return os.path.join(os.path.expanduser("~"), "Desktop")


def load_config():
    path = config_path()
    if not os.path.isfile(path):
        raise ConfigError(
            "Config not found: %s\n"
            "Run: python wechat_dual.py init   (or copy config.example.json to config.json and edit it)"
            % path
        )
    try:
        # utf-8-sig tolerates files saved by Notepad with BOM
        with open(path, "r", encoding="utf-8-sig") as f:
            cfg = json.load(f)
    except json.JSONDecodeError as e:
        raise ConfigError("Invalid JSON in %s: %s" % (path, e))
    base = os.path.dirname(os.path.abspath(path))

    for key in ("wechat_dir", "data_dir"):
        if not cfg.get(key):
            raise ConfigError("Missing config field: " + key)
        cfg[key] = _resolve(base, cfg[key])

    cfg["state_dir"] = _resolve(base, cfg.get("state_dir") or "state")
    cfg["shortcut_dir"] = _resolve(base, cfg.get("shortcut_dir") or desktop_dir())

    accounts = cfg.get("accounts")
    if not isinstance(accounts, list) or len(accounts) != 2:
        raise ConfigError("config.accounts must contain exactly two account objects")

    keys = set()
    exes = set()
    for i, acc in enumerate(accounts):
        for field in ("key", "exe", "wxid", "title", "icon"):
            if not acc.get(field):
                raise ConfigError("accounts[%d] missing field: %s" % (i, field))
        key = acc["key"]
        if key in keys:
            raise ConfigError("duplicate account key: " + key)
        keys.add(key)
        acc["exe"] = _resolve(cfg["wechat_dir"], acc["exe"])
        exe_name = os.path.basename(acc["exe"]).lower()
        if exe_name in exes:
            raise ConfigError("two accounts must use different exe files: " + exe_name)
        exes.add(exe_name)
        acc["icon"] = _resolve(base, acc["icon"])
        if acc.get("tray_icon"):
            acc["tray_icon"] = _resolve(base, acc["tray_icon"])
        acc["key"] = str(key)
        acc.setdefault("uid", i + 1)
        acc.setdefault("label", acc["title"])
        acc.setdefault("tray_tip", acc["title"])
        acc.setdefault("shortcut_name", "WeChat-%s.lnk" % key)
    return cfg


def is_placeholder_wxid(wxid):
    wxid = str(wxid or "")
    upper = wxid.upper()
    return (not wxid.startswith("wxid_")) or any(tag in upper for tag in PLACEHOLDER_WXID)


def pythonw(cfg):
    p = cfg.get("pythonw")
    if p:
        p = _resolve(os.path.dirname(os.path.abspath(config_path())), p)
        if os.path.isfile(p):
            return p
    exe = os.path.abspath(sys.executable)
    cand = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.isfile(cand):
        return cand
    found = shutil.which("pythonw.exe")
    if found:
        return found
    return exe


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


def wxid_from_path(path):
    m = WXID_RE.search(str(path))
    return m.group(1) if m else ""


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
