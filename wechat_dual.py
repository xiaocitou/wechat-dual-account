# -*- coding: utf-8 -*-
"""WeChat 4.x dual-account launcher for Windows.

Each account keeps its own credential snapshot in state/creds/<key>/ and
all_users/config is a directory junction switched right before that account's
process starts.  This is what makes both accounts remember their own login
instead of both landing on the same WeChat ID after every reboot.

Commands:
  init [--force] [--wechat-dir DIR] [--data-dir DIR] [--pythonw PATH] [--desktop DIR]
  doctor                     Read-only checklist of environment, config and login state
  snapshot <key>             Save live all_users/config credentials and bind the live wxid
  boot [--login] [--force]   Start both accounts (or fill the missing one)
  start <key> [--force]      Start only one missing/specific account
  stop [--force]             Gracefully close all WeChat processes
  enter                      Click "进入微信" on visible login windows
  status                     Read-only status report
  whoami                     Show wxid of currently logged-in WeChat root processes
  pause | resume             Create / remove the automation pause flag
  install | uninstall        Create/remove autostart entries and desktop shortcuts
"""
import ctypes
import ctypes.wintypes as w
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
import winreg
from collections import namedtuple

import _winapi
import psutil
import win32con
import win32gui
import win32process

from common import (
    ROOT,
    ConfigError,
    config_path,
    desktop_dir,
    is_placeholder_wxid,
    load_config,
    log as write_log,
    log_path,
    pythonw,
    user_idle_seconds,
    wxid_from_path,
)

ICON_GUARD = "wechat_icons_guard.py"
TRAY_GUARD = "wechat_tray_guard.py"
BOOT_MUTEX_NAME = "WeChatDualAccount_BootLock"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_PREFIX = "WeChatDualAccount_"
AUTOSTART = {
    "Auto": ("wechat_dual.py", ["boot", "--login"]),
    "IconsGuard": (ICON_GUARD, ["run"]),
    "TrayGuard": (TRAY_GUARD, ["run"]),
}

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.GetTickCount.restype = w.DWORD
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, w.BOOL, w.LPCWSTR]
kernel32.CreateMutexW.restype = w.HANDLE
user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.GetDpiForWindow.argtypes = [w.HWND]
user32.GetDpiForWindow.restype = ctypes.c_uint

CFG = None
_uia_warned = False
Window = namedtuple("Window", "hwnd pid cls title width height style lw lh")


def log(msg):
    if CFG is not None:
        write_log(CFG, "boot.log", msg)


# --------------------------------------------------------------------------- #
# Config / accounts
# --------------------------------------------------------------------------- #
def account_list():
    return CFG["accounts"]


def account_keys():
    return [a["key"] for a in account_list()]


def account_by_key(key):
    for a in account_list():
        if a["key"] == key:
            return a
    raise ConfigError("Unknown account key: %r (valid: %s)" % (key, ", ".join(account_keys())))


def wechat_exes():
    return tuple(os.path.basename(a["exe"]).lower() for a in account_list())


def config_junction_path():
    return os.path.join(CFG["data_dir"], "all_users", "config")


def cred_dir(key):
    return os.path.join(CFG["state_dir"], "creds", key)


def pause_flag_path():
    return os.path.join(CFG["state_dir"], "pause_auto.flag")


def is_paused():
    return os.path.exists(pause_flag_path())


def key_by_exe_name(name):
    name = (name or "").lower()
    for a in account_list():
        if os.path.basename(a["exe"]).lower() == name:
            return a["key"]
    return ""


# --------------------------------------------------------------------------- #
# Process / window helpers
# --------------------------------------------------------------------------- #
def proc_name(pid):
    try:
        return (psutil.Process(pid).name() or "").lower()
    except Exception:
        return ""


def proc_alive(pid):
    try:
        return psutil.Process(pid).is_running()
    except Exception:
        return False


def wxid_of_pid(pid):
    try:
        for f in psutil.Process(pid).open_files():
            found = wxid_from_path(f.path)
            if found:
                return found
    except Exception:
        pass
    return ""


def wechat_procs():
    names = wechat_exes()
    out = []
    for p in psutil.process_iter(["pid", "name", "create_time"]):
        try:
            if (p.info["name"] or "").lower() in names:
                out.append(p.info)
        except Exception:
            pass
    return out


def account_of_pid(pid):
    wxids = {
        a["wxid"]: a["key"] for a in account_list()
        if not is_placeholder_wxid(a["wxid"])
    }
    if wxids:
        found = wxid_of_pid(pid)
        if found in wxids:
            return wxids[found]
    return key_by_exe_name(proc_name(pid))


def running_multi_accounts():
    """{account_key: pid} for root WeChat processes started with --multi."""
    names = wechat_exes()
    out = {}
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            name = (p.info["name"] or "").lower()
            cmd = p.info["cmdline"] or []
            if name in names and "--multi" in cmd:
                key = account_of_pid(p.info["pid"]) or key_by_exe_name(name)
                if key and key not in out:
                    out[key] = p.info["pid"]
        except Exception:
            pass
    return out


def detect_live_wxids():
    """{wxid: (pid, exe_name)} for logged-in WeChat root processes."""
    names = wechat_exes()
    found = {}
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            nm = (p.info["name"] or "").lower()
            if nm not in names:
                continue
            cmd = p.info["cmdline"] or []
            if any(str(x).startswith("--type=") for x in cmd):
                continue
            wxid = wxid_of_pid(p.info["pid"])
            if wxid:
                found.setdefault(wxid, (p.info["pid"], nm))
        except Exception:
            pass
    return found


def _qtish(cls):
    return cls.startswith("Qt") or cls.startswith("mmui::")


def window_dpi(hwnd):
    try:
        dpi = user32.GetDpiForWindow(hwnd)
        if dpi:
            return int(dpi)
    except Exception:
        pass
    return 96


def wechat_windows():
    """Visible top-level WeChat windows (offscreen helper windows skipped)."""
    names = wechat_exes()
    res = []

    def cb(h, _):
        try:
            if not win32gui.IsWindowVisible(h):
                return True
            _, pid = win32process.GetWindowThreadProcessId(h)
            if proc_name(pid) not in names:
                return True
            cls = win32gui.GetClassName(h)
            l, t, r, b = win32gui.GetWindowRect(h)
            width, height = r - l, b - t
            if width <= 0 or height <= 0 or l < -10000 or t < -10000:
                return True  # Qt offscreen helper / minimized-to-tray stub
            dpi = window_dpi(h)
            lw = width * 96.0 / dpi
            lh = height * 96.0 / dpi
            style = win32gui.GetWindowLong(h, win32con.GWL_STYLE)
            res.append(Window(h, pid, cls, win32gui.GetWindowText(h), width, height, style, lw, lh))
        except Exception:
            pass
        return True

    win32gui.EnumWindows(cb, None)
    return res


def is_login_win(win):
    # Compare logical (DPI-independent) size so 125%~200% scaling does not
    # misclassify the small login dialog as the main window.
    return _qtish(win.cls) and win.lw <= 520 and win.lh <= 520


def is_main_win(win):
    return _qtish(win.cls) and (win.lw > 520 or win.lh > 520)


# --------------------------------------------------------------------------- #
# Mutex / office idle gate
# --------------------------------------------------------------------------- #
def acquire_boot_lock():
    """Handle on success, False if another boot/start holds the lock, None on error."""
    h = kernel32.CreateMutexW(None, True, BOOT_MUTEX_NAME)
    if not h:
        return None
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(h)
        return False
    return h


def release_boot_lock(h):
    try:
        kernel32.ReleaseMutex(h)
    except Exception:
        pass
    try:
        kernel32.CloseHandle(h)
    except Exception:
        pass


def wait_office_idle(need=6.0, timeout=120.0):
    """Office-first gate: only launch when the user has been idle long enough."""
    t0 = time.time()
    while True:
        if is_paused():
            log("paused by flag, skip")
            return False
        idle = user_idle_seconds()
        if idle >= need:
            return True
        if time.time() - t0 >= timeout:
            log("office busy (idle=%.1fs for %.0fs), skip this run" % (idle, timeout))
            return False
        time.sleep(0.5)


def _tcp_online(host="weixin.qq.com", port=443, timeout=3.0):
    import socket
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_network(timeout=180.0, interval=1.0):
    """Wait until WeChat servers are reachable before spawning instances.

    If WeChat launches while offline, it fails to validate the cached login,
    shows the QR page, and never retries after the network comes back.
    """
    t0 = time.time()
    logged = False
    while True:
        if _tcp_online():
            if logged:
                log("network ready after %.1fs" % (time.time() - t0))
            return True
        if not logged:
            log("waiting for network before launching WeChat ...")
            logged = True
        if time.time() - t0 >= timeout:
            log("WARN network not ready after %.0fs, continue anyway" % timeout)
            return False
        time.sleep(interval)


# --------------------------------------------------------------------------- #
# Executable version sync (WeChat auto-upgrade)
# --------------------------------------------------------------------------- #
class _VS_FIXEDFILEINFO(ctypes.Structure):
    _fields_ = [("dwSignature", w.DWORD), ("dwStrucVersion", w.DWORD),
                ("dwFileVersionMS", w.DWORD), ("dwFileVersionLS", w.DWORD),
                ("dwProductVersionMS", w.DWORD), ("dwProductVersionLS", w.DWORD),
                ("dwFileFlagsMask", w.DWORD), ("dwFileFlags", w.DWORD),
                ("dwFileOS", w.DWORD), ("dwFileType", w.DWORD),
                ("dwFileSubtype", w.DWORD), ("dwFileDateMS", w.DWORD),
                ("dwFileDateLS", w.DWORD)]


def file_version(path):
    """Read Windows PE file version without third-party dependencies."""
    try:
        version = ctypes.WinDLL("version")
        version.GetFileVersionInfoSizeW.argtypes = [w.LPCWSTR, ctypes.POINTER(w.DWORD)]
        version.GetFileVersionInfoSizeW.restype = w.DWORD
        version.GetFileVersionInfoW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p]
        version.GetFileVersionInfoW.restype = w.BOOL
        version.VerQueryValueW.argtypes = [ctypes.c_void_p, w.LPCWSTR,
                                           ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(w.UINT)]
        version.VerQueryValueW.restype = w.BOOL
        handle = w.DWORD()
        size = version.GetFileVersionInfoSizeW(path, ctypes.byref(handle))
        if not size:
            return ""
        buf = ctypes.create_string_buffer(size)
        if not version.GetFileVersionInfoW(path, 0, size, buf):
            return ""
        ptr = ctypes.c_void_p()
        length = w.UINT()
        if not version.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length)):
            return ""
        fi = ctypes.cast(ptr, ctypes.POINTER(_VS_FIXEDFILEINFO)).contents
        return "%d.%d.%d.%d" % (fi.dwFileVersionMS >> 16, fi.dwFileVersionMS & 0xFFFF,
                                fi.dwFileVersionLS >> 16, fi.dwFileVersionLS & 0xFFFF)
    except Exception:
        return ""


def sync_blue_exe():
    """Keep the colored exe copy in step with Weixin.exe after auto-upgrades.

    WeChat 4.x shuts down an older-version copy when the newer main exe starts,
    so a stale WeixinBlue.exe silently kills the second account on boot.
    """
    exes = []
    for acc in account_list():
        p = acc.get("exe", "")
        if p and os.path.isfile(p) and p.lower() not in [x.lower() for x in exes]:
            exes.append(p)
    if len(exes) < 2:
        return True
    main = exes[0]
    mv = file_version(main)
    if not mv:
        return True
    ok = True
    for copy_exe in exes[1:]:
        if os.path.dirname(copy_exe).lower() != os.path.dirname(main).lower():
            continue
        cv = file_version(copy_exe)
        if cv == mv:
            continue
        try:
            shutil.copyfile(main, copy_exe)
            shutil.copystat(main, copy_exe)
            log("blue exe synced: %s -> %s (%s)" % (cv or "missing", mv, os.path.basename(copy_exe)))
        except Exception as e:
            log("WARN blue exe sync failed (%s): %r" % (os.path.basename(copy_exe), e))
            ok = False
    return ok


# --------------------------------------------------------------------------- #
# Credentials / junction
# --------------------------------------------------------------------------- #
def _norm_path(p):
    return os.path.normcase(os.path.normpath(p.replace("\\\\?\\", "")))


def set_cred(key):
    """Point all_users/config at state/creds/<key> (works while WeChat is running)."""
    target = cred_dir(key)
    if not os.path.isfile(os.path.join(target, "global_config")):
        raise RuntimeError(
            "缺少账号 %s 的登录凭证快照: %s\n请先登录该账号并运行: python wechat_dual.py snapshot %s"
            % (key, target, key)
        )
    junction = config_junction_path()
    last_err = None
    for _ in range(12):
        try:
            if os.path.lexists(junction):
                if not os.path.isjunction(junction):
                    raise RuntimeError(
                        "all_users\\config 还是普通文件夹，不能直接切换凭证。\n"
                        "请先完全退出微信，把它重命名为 config.orig，再重新运行。\n路径: " + junction
                    )
                try:
                    if _norm_path(os.readlink(junction)) == _norm_path(target):
                        return
                except OSError:
                    pass
                os.rmdir(junction)
            _winapi.CreateJunction(target, junction)
            log("cred -> " + key)
            return
        except RuntimeError:
            raise
        except OSError as e:
            last_err = e
            time.sleep(0.35)
    raise RuntimeError("切换凭证目录失败 (%s): %r" % (key, last_err))


def update_config_wxid(key, wxid):
    path = config_path()
    with open(path, "r", encoding="utf-8-sig") as f:
        raw = json.load(f)
    for acc in raw.get("accounts", []):
        if acc.get("key") == key:
            acc["wxid"] = wxid
            break
    with open(path, "w", encoding="utf-8") as f:
        json.dump(raw, f, ensure_ascii=False, indent=2)
        f.write("\n")


def snapshot_cred(key):
    """Back up the live all_users/config directory and bind the current wxid."""
    account_by_key(key)
    live = config_junction_path()
    target = cred_dir(key)
    if not os.path.isdir(live):
        raise RuntimeError("找不到微信配置目录: " + live)

    if os.path.isjunction(live):
        try:
            link = _norm_path(os.readlink(live))
            creds_root = _norm_path(os.path.join(CFG["state_dir"], "creds"))
            if link == _norm_path(target):
                print("creds/%s 已是当前生效凭证（junction），无需再复制。" % key)
                return
            elif link.startswith(_norm_path(creds_root) + os.sep):
                linked_key = os.path.basename(link)
                raise RuntimeError(
                    "all_users\\config 已指向 creds\\%s，不能再复制成 creds\\%s（会串号）。\n"
                    "首次配置请先在各账号登录后分别 snapshot；运行中登录更新会直接写入各自快照，无需重复 snapshot。"
                    % (linked_key, key)
                )
        except RuntimeError:
            raise
        except OSError:
            pass

    # Copy the whole config directory (client_config / sqlite 等不只 2 个文件)
    tmp = target + ".tmp"
    if os.path.exists(tmp):
        shutil.rmtree(tmp)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    shutil.copytree(live, tmp)
    if os.path.exists(target):
        shutil.rmtree(target)
    os.replace(tmp, target)
    print("saved %s -> %s" % (key, target))

    live_wxids = detect_live_wxids()
    if len(live_wxids) == 1:
        wxid = next(iter(live_wxids))
        if account_by_key(key).get("wxid") != wxid:
            update_config_wxid(key, wxid)
            print("已自动绑定当前登录账号: accounts[%s].wxid = %s" % (key, wxid))
        else:
            print("wxid 已绑定:", wxid)
    else:
        print(
            "提示: 检测到 %d 个已登录微信进程，未自动写入 wxid；"
            "请手动把 config.json 中该账号的 wxid 填对（数据目录下 wxid_* 文件夹名）。" % len(live_wxids)
        )


# --------------------------------------------------------------------------- #
# Spawn / click / close
# --------------------------------------------------------------------------- #
class STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", w.DWORD), ("lpReserved", w.LPWSTR), ("lpDesktop", w.LPWSTR),
        ("lpTitle", w.LPWSTR), ("dwX", w.DWORD), ("dwY", w.DWORD),
        ("dwXSize", w.DWORD), ("dwYSize", w.DWORD), ("dwXCountChars", w.DWORD),
        ("dwYCountChars", w.DWORD), ("dwFillAttribute", w.DWORD), ("dwFlags", w.DWORD),
        ("wShowWindow", w.WORD), ("cbReserved2", w.WORD), ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", w.HANDLE), ("hStdOutput", w.HANDLE), ("hStdError", w.HANDLE),
    ]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", w.HANDLE), ("hThread", w.HANDLE),
        ("dwProcessId", w.DWORD), ("dwThreadId", w.DWORD),
    ]


kernel32.CreateProcessW.argtypes = [
    ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_void_p,
    w.BOOL, w.DWORD, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_void_p,
]
kernel32.CreateProcessW.restype = w.BOOL


def spawn(exe):
    si = STARTUPINFOW()
    si.cb = ctypes.sizeof(si)
    pi = PROCESS_INFORMATION()
    cmd = '"%s" --multi' % exe
    ok = kernel32.CreateProcessW(
        None, cmd, None, None, False, 0, None, CFG["wechat_dir"],
        ctypes.byref(si), ctypes.byref(pi),
    )
    if ok:
        kernel32.CloseHandle(pi.hThread)
        kernel32.CloseHandle(pi.hProcess)
        log("spawn %s pid=%d" % (os.path.basename(exe), pi.dwProcessId))
        return pi.dwProcessId
    log("spawn FAILED %s err=%d" % (exe, ctypes.get_last_error()))
    return None


def wait_any_window(pid, timeout=25):
    t0 = time.time()
    while time.time() - t0 < timeout:
        for win in wechat_windows():
            if win.pid == pid:
                return win
        if not proc_alive(pid):
            log("pid=%d exited before showing a window" % pid)
            return None
        time.sleep(0.4)
    return None


def click_enter(hwnd):
    """Click the login button with background mouse messages (no cursor motion)."""
    global _uia_warned
    try:
        import uiautomation as auto
    except Exception as e:
        if not _uia_warned:
            _uia_warned = True
            log("uiautomation import failed: %r (run: pip install uiautomation)" % (e,))
        return False
    try:
        wnd = auto.ControlFromHandle(hwnd)
    except Exception:
        wnd = None
    if not wnd:
        return False
    found = []

    def walk(c, depth=0):
        if depth > 9 or found:
            return
        try:
            nm = c.Name or ""
            cn = c.ClassName or ""
            tname = str(getattr(c, "ControlTypeName", ""))
            if ("Button" in tname or "Button" in cn) and any(
                k in nm for k in ("进入微信", "登录", "进入", "Login", "Log in", "Open WeChat")
            ):
                r = c.BoundingRectangle
                if r.right > r.left and r.bottom > r.top:
                    found.append(r)
                    return
        except Exception:
            pass
        try:
            ch = c.GetFirstChildControl()
            while ch:
                walk(ch, depth + 1)
                if found:
                    return
                ch = ch.GetNextSiblingControl()
        except Exception:
            pass

    try:
        walk(wnd)
    except Exception as e:
        log("UIA walk err %r" % (e,))
        return False
    if not found:
        return False
    r = found[0]
    sx = int((r.left + r.right) // 2)
    sy = int((r.top + r.bottom) // 2)
    cx, cy = win32gui.ScreenToClient(hwnd, (sx, sy))
    lp = (cy << 16) | (cx & 0xFFFF)
    win32gui.PostMessage(hwnd, 0x0200, 0, lp)  # WM_MOUSEMOVE
    time.sleep(0.05)
    win32gui.PostMessage(hwnd, 0x0201, 1, lp)  # WM_LBUTTONDOWN
    time.sleep(0.08)
    win32gui.PostMessage(hwnd, 0x0202, 0, lp)  # WM_LBUTTONUP
    log("POST click 进入微信 screen=(%d,%d) client=(%d,%d) hwnd=%s" % (sx, sy, cx, cy, hex(hwnd)))
    return True


def auto_enter(timeout=90, pid=None):
    """Click login buttons until all expected main windows are up."""
    t0 = time.time()
    last = {}
    while time.time() - t0 < timeout:
        if is_paused():
            log("auto_enter paused by flag")
            return False
        wins = [x for x in wechat_windows() if pid is None or x.pid == pid]
        mains = [x for x in wins if is_main_win(x)]
        logins = [x for x in wins if is_login_win(x)]
        if pid is None:
            if len(mains) >= len(account_list()) and not logins:
                log("auto_enter OK: %d main windows" % len(mains))
                return True
        else:
            if mains and not logins:
                log("auto_enter OK: pid=%d main window" % pid)
                return True
            if not wins and time.time() - t0 > 8 and proc_alive(pid):
                log("auto_enter pid=%d: no visible window after 8s, assume minimized to tray" % pid)
                return True
        for win in logins:
            h = win.hwnd
            if time.time() - last.get(h, 0) < 2.5:
                continue
            last[h] = time.time()
            try:
                click_enter(h)
            except Exception as e:
                log("click err %r" % (e,))
            time.sleep(1.0)
        time.sleep(0.6)
    wins = [x for x in wechat_windows() if pid is None or x.pid == pid]
    n_main = sum(1 for x in wins if is_main_win(x))
    n_login = sum(1 for x in wins if is_login_win(x))
    log("auto_enter TIMEOUT pid=%s mains=%d logins=%d" % (pid, n_main, n_login))
    if n_login > 0:
        msg = (
            "HINT: 窗口停在登录界面，后台点击「进入微信」无效——"
            "登录态可能已失效（常见于异常关机/断电/死机、换设备或触发微信安全验证），"
            "或启动时网络未就绪导致缓存登录未校验。请先确认网络可用后重试 boot --force；"
            "仍为二维码则手动扫码登录该账号一次，之后正常关机即可恢复开机自动上线。"
        )
        log(msg)
        try:
            print(msg)
        except Exception:
            pass
    return False


def proc_windows(pid):
    hs = []

    def cb(h, _):
        try:
            _, p = win32process.GetWindowThreadProcessId(h)
            if p == pid:
                hs.append(h)
        except Exception:
            pass
        return True

    win32gui.EnumWindows(cb, None)
    return hs


def graceful_close(timeout=12, force=False):
    """Ask WeChat to exit gracefully so it flushes its credential files.

    Force kill is never implicit: killing WeChat mid-write can corrupt the
    global_config snapshot that this project depends on.
    """
    procs = wechat_procs()
    if not procs:
        return True
    for p in procs:
        for h in proc_windows(p["pid"]):
            try:
                win32gui.SendMessageTimeout(h, win32con.WM_QUERYENDSESSION, 0, 0, 0x0002, 1500)
            except Exception:
                pass
    time.sleep(0.2)
    for p in procs:
        for h in proc_windows(p["pid"]):
            if win32gui.IsWindow(h):
                try:
                    win32gui.PostMessage(h, win32con.WM_ENDSESSION, 1, 0)
                except Exception:
                    pass
    t0 = time.time()
    while time.time() - t0 < timeout and wechat_procs():
        time.sleep(0.5)
    left = wechat_procs()
    if left and force:
        log("graceful close left %d procs, force kill requested" % len(left))
        for p in left:
            try:
                psutil.Process(p["pid"]).kill()
            except Exception:
                pass
        time.sleep(2.0)
        left = wechat_procs()
    elif left:
        log("graceful close left %d procs (not force-killed)" % len(left))
    return not left


# --------------------------------------------------------------------------- #
# Start one / boot both
# --------------------------------------------------------------------------- #
def start_account(key, timeout=40):
    """Start one account without touching the other running account."""
    acc = account_by_key(key)
    procs = running_multi_accounts()
    if key in procs:
        log("%s already running pid=%d" % (key, procs[key]))
        return True
    wait_network(20.0)
    set_cred(key)
    pid = spawn(acc["exe"])
    if not pid:
        return False
    if not wait_any_window(pid, 25):
        log("WARN %s window not detected (pid=%d)" % (key, pid))
        return False
    ok = auto_enter(timeout, pid=pid)
    log(("start_account OK: %s pid=%d" if ok else "start_account FAILED: %s pid=%d") % (key, pid))
    return ok


def ensure_guards():
    env = dict(os.environ)
    env["WECHAT_DUAL_CONFIG"] = config_path()
    running = " ".join(_running_guards()).lower()
    for script in (ICON_GUARD, TRAY_GUARD):
        if os.path.join(ROOT, script).lower() in running:
            continue
        try:
            subprocess.Popen(
                [pythonw(CFG), os.path.join(ROOT, script), "run"],
                cwd=ROOT, env=env, creationflags=0x08000000,
            )
        except Exception as e:
            log("guard start err %s: %r" % (script, e))


def boot(login=False, force=False):
    lock = acquire_boot_lock()
    if lock is False:
        log("=== boot skipped: another boot/start is running ===")
        return True
    if lock is None:
        log("=== boot skipped: cannot create boot lock ===")
        return False
    try:
        return _boot(login, force)
    except Exception:
        log("=== boot ERROR ===\n" + traceback.format_exc())
        try:
            print("boot failed; details in", log_path(CFG, "boot.log"))
        except Exception:
            pass
        return False
    finally:
        release_boot_lock(lock)


def _boot(login=False, force=False):
    log("=== boot === idle=%.1fs login=%s force=%s" % (user_idle_seconds(), login, force))
    if not login and not force:
        if not wait_office_idle(6.0, 120.0):
            log("=== boot skipped (office first) ===")
            return True

    existing = running_multi_accounts()
    if len(existing) >= len(account_list()):
        log("already online: " + ",".join("%s=%d" % kv for kv in sorted(existing.items())))
        ensure_guards()
        return True

    if existing:
        for key in account_keys():
            if key not in existing:
                log("starting missing account: " + key)
                try:
                    start_account(key)
                except Exception as e:
                    log("start %s failed: %r" % (key, e))
        ensure_guards()
        return True

    if wechat_procs():
        log("closing residual instances (%d procs)" % len(wechat_procs()))
        if not graceful_close(8):
            log("=== boot aborted: residual WeChat did not exit gracefully; run: python wechat_dual.py stop --force ===")
            return False

    sync_blue_exe()
    net_ok = wait_network(180.0 if login else 30.0)
    ok = _launch_all()
    if not ok and not net_ok and wait_network(45.0):
        # Offline at first launch -> WeChat is stuck on the QR page; retry once now that network is up.
        log("network became ready after offline launch; restarting WeChat once")
        if not graceful_close(8):
            log("=== boot retry skipped: residual WeChat did not exit gracefully ===")
            return False
        time.sleep(1.0)
        ok = _launch_all()
    online = running_multi_accounts()
    if ok and len(online) >= len(account_list()):
        log("=== boot done: both online (%s) ===" % ",".join("%s=%d" % kv for kv in sorted(online.items())))
    else:
        log("=== boot incomplete: online=%s ===" % sorted(online.keys()))
    return len(online) >= len(account_list())


def _launch_all():
    for i, acc in enumerate(account_list()):
        try:
            set_cred(acc["key"])
        except Exception as e:
            log("set_cred %s failed: %s" % (acc["key"], e))
            return False
        pid = spawn(acc["exe"])
        if pid and wait_any_window(pid, 25):
            log("%s login window up" % acc["key"])
        else:
            log("WARN %s window not detected" % acc["key"])
        if i + 1 < len(account_list()):
            time.sleep(2.0)
    ensure_guards()
    return auto_enter(100)


# --------------------------------------------------------------------------- #
# Detection / init / doctor
# --------------------------------------------------------------------------- #
def find_install_dir():
    candidates = []
    for root, sub in (
        (winreg.HKEY_CURRENT_USER, r"Software\Tencent\Weixin"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Tencent\Weixin"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Tencent\Weixin"),
    ):
        try:
            with winreg.OpenKey(root, sub) as k:
                val = winreg.QueryValueEx(k, "InstallPath")[0]
                if val:
                    candidates.append(val)
        except OSError:
            pass
    try:
        for p in psutil.process_iter(["name", "exe"]):
            nm = (p.info["name"] or "").lower()
            if nm in ("weixin.exe", "weixinblue.exe") and p.info.get("exe"):
                candidates.append(os.path.dirname(p.info["exe"]))
    except Exception:
        pass
    for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            candidates.append(os.path.join(base, "Tencent", "Weixin"))
    candidates.append(r"C:\Program Files\Tencent\Weixin")
    seen = set()
    for c in candidates:
        try:
            c = os.path.normpath(c)
            key = c.lower()
            if key in seen:
                continue
            seen.add(key)
            if os.path.isfile(os.path.join(c, "Weixin.exe")):
                return c
        except Exception:
            pass
    return ""


def find_data_dir():
    try:
        for p in psutil.process_iter(["pid", "name"]):
            nm = (p.info["name"] or "").lower()
            if nm not in ("weixin.exe", "weixinblue.exe"):
                continue
            try:
                for f in psutil.Process(p.info["pid"]).open_files():
                    parts = os.path.normpath(str(f.path)).split(os.sep)
                    for i, seg in enumerate(parts):
                        if seg.lower() == "xwechat_files":
                            cand = os.sep.join(parts[: i + 1])
                            if i == 0:
                                cand = cand + os.sep
                            if os.path.isdir(os.path.join(cand, "all_users")):
                                return os.path.normpath(cand)
            except Exception:
                pass
    except Exception:
        pass
    docs_candidates = []
    try:
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:  # CSIDL_PERSONAL
            docs_candidates.append(buf.value)
    except Exception:
        pass
    home = os.path.expanduser("~")
    docs_candidates += [
        os.path.join(home, "Documents"),
        os.path.join(home, "OneDrive", "Documents"),
        os.path.join(home, "OneDrive", "文档"),
    ]
    for docs in docs_candidates:
        cand = os.path.join(docs, "xwechat_files")
        if os.path.isdir(os.path.join(cand, "all_users")):
            return os.path.normpath(cand)
    return ""


def _parse_opts(args):
    opts = {}
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--force":
            opts["force"] = True
            i += 1
        elif a.startswith("--") and i + 1 < len(args):
            opts[a[2:].replace("-", "_")] = args[i + 1]
            i += 2
        else:
            i += 1
    return opts


def cmd_init(args):
    opts = _parse_opts(args)
    target = config_path()
    if os.path.exists(target) and not opts.get("force"):
        print("config.json 已存在，不覆盖:", target)
        print("如要重新生成，请加 --force（会覆盖现有配置）。")
        return 1

    wechat_dir = os.path.normpath(opts.get("wechat_dir") or find_install_dir() or "")
    data_dir = os.path.normpath(opts.get("data_dir") or find_data_dir() or "")
    if not wechat_dir or not os.path.isfile(os.path.join(wechat_dir, "Weixin.exe")):
        print("找不到微信安装目录（需包含 Weixin.exe）。请用 --wechat-dir 指定，例如:")
        print('  python wechat_dual.py init --wechat-dir "C:\\Program Files\\Tencent\\Weixin"')
        return 1
    if not data_dir or not os.path.isdir(os.path.join(data_dir, "all_users")):
        print("找不到微信数据目录（需包含 all_users 子目录）。请先启动一次微信，或用 --data-dir 指定 xwechat_files 路径。")
        return 1

    import make_icons
    make_icons.generate()

    cfg_dir = os.path.dirname(os.path.abspath(target))
    same_dir = _norm_path(cfg_dir) == _norm_path(ROOT)

    def icon_ref(name):
        return "icons/" + name if same_dir else os.path.join(ROOT, "icons", name)

    pyw = opts.get("pythonw")
    if not pyw:
        cand = os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "pythonw.exe")
        pyw = cand if os.path.isfile(cand) else ""
    desktop = opts.get("desktop") or desktop_dir()

    raw = {
        "wechat_dir": wechat_dir,
        "data_dir": data_dir,
        "pythonw": pyw,
        "shortcut_dir": desktop,
        "state_dir": "state",
        "accounts": [
            {
                "key": "green",
                "label": "账号 A（绿）",
                "exe": "Weixin.exe",
                "wxid": "wxid_REPLACE_ME_GREEN",
                "title": "微信-A（绿）",
                "tray_tip": "微信-A（绿色）",
                "shortcut_name": "微信-A.lnk",
                "icon": icon_ref("wechat_green.ico"),
                "uid": 1,
            },
            {
                "key": "blue",
                "label": "账号 B（蓝）",
                "exe": "WeixinBlue.exe",
                "wxid": "wxid_REPLACE_ME_BLUE",
                "title": "微信-B（蓝）",
                "tray_tip": "微信-B（蓝色）",
                "shortcut_name": "微信-B.lnk",
                "icon": icon_ref("wechat_blue.ico"),
                "tray_icon": icon_ref("wechat_blue.ico"),
                "uid": 2,
            },
        ],
    }
    os.makedirs(cfg_dir, exist_ok=True)
    with open(target, "w", encoding="utf-8") as f:
        json.dump(raw, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print("已生成配置:", target)
    print("  wechat_dir :", wechat_dir)
    print("  data_dir   :", data_dir)
    print("  pythonw    :", pyw or "(自动: 当前 Python 同目录 pythonw.exe)")
    print("  desktop    :", desktop)
    print("  icons      : 已生成 icons/wechat_green.ico, icons/wechat_blue.ico")
    print("")
    print("下一步：")
    print("  1) 先登录账号 A（绿色），运行: python wechat_dual.py snapshot green")
    print("  2) 退出后登录账号 B（蓝色），运行: python wechat_dual.py snapshot blue")
    print("  3) 完全退出微信，把 all_users\\config 改名为 config.orig")
    print("  4) 若还没有 WeixinBlue.exe: python make_blue_exe.py --src ... --dst ...")
    print("  5) python wechat_dual.py boot --force  &&  python wechat_dual.py install")
    return 0


def _md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _check_autostart(cfg):
    out = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            for name in AUTOSTART:
                full = AUTOSTART_PREFIX + name
                try:
                    out[name] = winreg.QueryValueEx(k, full)[0]
                except FileNotFoundError:
                    out[name] = ""
    except OSError:
        pass
    return out


def cmd_doctor():
    fails = []
    warns = []

    def ok(msg):
        print("  [OK]   " + msg)

    def warn(msg, hint=""):
        warns.append(msg)
        print("  [WARN] " + msg)
        if hint:
            print("         -> " + hint)

    def fail(msg, hint=""):
        fails.append(msg)
        print("  [FAIL] " + msg)
        if hint:
            print("         -> " + hint)

    print("== 运行环境 ==")
    bits = "64-bit" if sys.maxsize > 2 ** 32 else "32-bit"
    print("  Python %s (%s) | %s" % (sys.version.split()[0], bits, sys.platform))
    if sys.maxsize <= 2 ** 32:
        fail("Python 是 32 位，托盘着色/常规功能需要 64 位 Python")
    for mod in ("psutil", "win32gui", "win32process", "uiautomation"):
        if importlib.util.find_spec(mod):
            ok("依赖 " + mod)
        else:
            fail("缺少依赖 " + mod, "pip install -r requirements.txt")
    if importlib.util.find_spec("pefile"):
        ok("可选依赖 pefile（重着色 WeixinBlue.exe 图标用）")
    else:
        warn("未安装 pefile：make_blue_exe.py 只会生成普通副本（不影响区分）")

    print("== 配置与路径 ==")
    try:
        cfg = load_config()
    except ConfigError as e:
        fail("配置无效: %s" % str(e).splitlines()[0], "python wechat_dual.py init")
        print("")
        print("结果: %d 个阻塞问题, %d 个提醒" % (len(fails), len(warns)))
        return 1
    ok("config: " + config_path())

    if os.path.isdir(cfg["wechat_dir"]):
        ok("wechat_dir: " + cfg["wechat_dir"])
    else:
        fail("wechat_dir 不存在: " + cfg["wechat_dir"])
    for acc in cfg["accounts"]:
        if os.path.isfile(acc["exe"]):
            ok("%s exe: %s" % (acc["key"], acc["exe"]))
        elif os.path.basename(acc["exe"]).lower() == "weixin.exe":
            fail("找不到微信主程序: " + acc["exe"])
        else:
            warn("缺少 %s（第二个账号的 exe 副本）" % acc["exe"],
                 'python make_blue_exe.py --src "%s" --dst "%s"'
                 % (os.path.join(cfg["wechat_dir"], "Weixin.exe"), acc["exe"]))
        if not os.path.isfile(acc["icon"]):
            fail("缺少图标: " + acc["icon"], "python -c \"import make_icons; make_icons.generate()\"")
        if acc.get("tray_icon") and not os.path.isfile(acc["tray_icon"]):
            warn("缺少 tray_icon: " + acc["tray_icon"], "重新生成图标或从 config.json 删除该字段")

    if os.path.isdir(cfg["data_dir"]):
        ok("data_dir: " + cfg["data_dir"])
    else:
        fail("data_dir 不存在: " + cfg["data_dir"], "先用微信登录一次或用 --data-dir 指定")

    junction = config_junction_path()
    if os.path.lexists(junction):
        if os.path.isjunction(junction):
            try:
                target = os.readlink(junction).replace("\\\\?\\", "")
                if os.path.isdir(target):
                    ok("all_users/config junction -> " + target)
                else:
                    fail("junction 指向不存在的目录: " + target)
            except OSError as e:
                warn("读取 junction 失败: %r" % (e,))
        elif os.path.isdir(junction):
            warn("all_users/config 还是普通文件夹",
                 "首次配置：完全退出微信后把它重命名为 config.orig，再运行 boot")
        else:
            fail("all_users/config 不是目录: " + junction)
    else:
        backup = os.path.join(os.path.dirname(junction), "config.orig")
        if os.path.isdir(backup):
            ok("all_users/config 已备份为 config.orig，首次 boot 会自动创建 junction")
        else:
            fail("找不到 all_users/config（也没有 config.orig 备份）: " + junction,
                 "检查 config.json 的 data_dir 是否指向 xwechat_files")

    print("== 凭证快照与账号绑定 ==")
    cred_hashes = {}
    for acc in cfg["accounts"]:
        key = acc["key"]
        d = cred_dir(key)
        gc = os.path.join(d, "global_config")
        if os.path.isfile(gc):
            cred_hashes[key] = _md5(gc)
            extra = os.path.isdir(os.path.join(d, "sqlite"))
            ok("creds/%s 已保存%s" % (key, "" if extra else "（旧版仅 2 个文件，建议重新 snapshot）"))
            if not extra:
                warn("creds/%s 缺少目录结构（可能由旧版 snapshot 生成），建议当前账号登录后重新 snapshot" % key)
        else:
            warn("creds/%s 还没有凭证快照" % key, "登录该账号后运行: python wechat_dual.py snapshot %s" % key)
        if is_placeholder_wxid(acc.get("wxid")):
            warn("accounts[%s].wxid 尚未绑定真实 wxid" % key,
                 "登录该账号后运行: python wechat_dual.py snapshot %s（会自动写入 wxid）" % key)
    if len(cred_hashes) == 2:
        vals = list(cred_hashes.values())
        if vals[0] == vals[1]:
            fail("两个账号的 global_config 完全相同 → 开机后两个窗口会登进同一个号",
                 "分别正常登录两个不同账号后各自 snapshot 一次")
        else:
            ok("两个凭证快照内容不同（账号已分离）")
    wxids = [a.get("wxid", "") for a in cfg["accounts"]]
    if not any(is_placeholder_wxid(x) for x in wxids) and len(set(wxids)) < 2:
        fail("两个账号配置了相同的 wxid")

    print("== 启动与快捷方式 ==")
    pyw = pythonw(cfg)
    if os.path.isfile(pyw):
        ok("pythonw: " + pyw)
    else:
        warn("pythonw 不存在: %s（将用 python.exe，会弹控制台窗口）" % pyw)
    if os.path.isdir(cfg["shortcut_dir"]):
        ok("shortcut_dir: " + cfg["shortcut_dir"])
    else:
        warn("桌面目录不存在: " + cfg["shortcut_dir"], "重新运行 init 或修改 config.json 的 shortcut_dir")
    auto = _check_autostart(cfg)
    for name, (script, extra) in AUTOSTART.items():
        val = auto.get(name, "")
        if not val:
            warn("未注册开机自启: " + AUTOSTART_PREFIX + name, "python wechat_dual.py install")
        elif os.path.join(ROOT, script).lower() not in val.lower():
            warn("自启项 %s%s 指向旧路径" % (AUTOSTART_PREFIX, name), "python wechat_dual.py install")
        elif pythonw(cfg).lower() not in val.lower():
            warn("自启项 %s%s 的解释器与当前不一致" % (AUTOSTART_PREFIX, name), "python wechat_dual.py install")
        else:
            ok("自启项 " + AUTOSTART_PREFIX + name)
    for acc in cfg["accounts"]:
        p = os.path.join(cfg["shortcut_dir"], acc["shortcut_name"])
        if os.path.isfile(p):
            ok("快捷方式: " + p)
        else:
            warn("缺少快捷方式: " + p, "python wechat_dual.py install")

    print("== 当前运行状态（只读） ==")
    online = running_multi_accounts()
    for key in account_keys():
        if key in online:
            ok("账号 %s 在线 pid=%d" % (key, online[key]))
        else:
            print("  [INFO] 账号 %s 未在 --multi 模式运行" % key)
    live = detect_live_wxids()
    if live:
        for wxid, (pid, nm) in live.items():
            print("  [INFO] 已登录进程 %s pid=%d wxid=%s" % (nm, pid, wxid))
    guards = _running_guards()
    if any(ICON_GUARD in g for g in guards):
        ok("任务栏图标守护在运行")
    else:
        print("  [INFO] 任务栏图标守护未运行（boot 时会自动拉起）")
    if any(TRAY_GUARD in g for g in guards):
        ok("托盘着色守护在运行")
    else:
        print("  [INFO] 托盘着色守护未运行（boot 时会自动拉起）")
    print("  [INFO] paused=%s idle_seconds=%.1f" % (is_paused(), user_idle_seconds()))

    print("")
    if fails:
        print("结果: %d 个阻塞问题, %d 个提醒 —— 请先处理 [FAIL]" % (len(fails), len(warns)))
        return 1
    print("结果: 没有阻塞问题, %d 个提醒" % len(warns))
    return 0


# --------------------------------------------------------------------------- #
# Install / uninstall
# --------------------------------------------------------------------------- #
def _running_guards():
    out = []
    for p in psutil.process_iter(["pid", "cmdline"]):
        try:
            cmd = " ".join(p.info["cmdline"] or [])
            if ICON_GUARD in cmd or TRAY_GUARD in cmd:
                out.append(cmd)
        except Exception:
            pass
    return out


def _stop_guards():
    for p in psutil.process_iter(["pid", "cmdline"]):
        try:
            cmd = " ".join(p.info["cmdline"] or [])
            if ICON_GUARD in cmd or TRAY_GUARD in cmd:
                psutil.Process(p.info["pid"]).terminate()
        except Exception:
            pass


def install_shortcuts(cfg):
    import win32com.client
    desktop = cfg["shortcut_dir"]
    os.makedirs(desktop, exist_ok=True)
    shell = win32com.client.Dispatch("WScript.Shell")
    args = subprocess.list2cmdline([os.path.join(ROOT, "wechat_dual.py"), "boot", "--force"])
    for acc in cfg["accounts"]:
        path = os.path.join(desktop, acc["shortcut_name"])
        sc = shell.CreateShortcut(path)
        sc.TargetPath = pythonw(cfg)
        sc.Arguments = args
        sc.WorkingDirectory = ROOT
        sc.IconLocation = acc["icon"] + ",0"
        sc.Description = acc["label"]
        sc.Save()
        v = shell.CreateShortcut(path)
        print("shortcut:", path)
        print("  target:", v.TargetPath)
        print("  args:  ", v.Arguments)
        print("  icon:  ", v.IconLocation)


def install_autostart(cfg):
    pyw = pythonw(cfg)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        for name, (script, extra) in AUTOSTART.items():
            cmd = subprocess.list2cmdline([pyw, os.path.join(ROOT, script)] + extra)
            winreg.SetValueEx(key, AUTOSTART_PREFIX + name, 0, winreg.REG_SZ, cmd)
            print("autostart:", AUTOSTART_PREFIX + name, "=", cmd)


def cmd_install():
    cfg = load_config()
    try:
        install_shortcuts(cfg)
    except Exception as e:
        print("ERROR creating shortcuts:", e)
        print("请确认已运行 pip install -r requirements.txt（需要 pywin32 的 win32com）")
        return 1
    install_autostart(cfg)
    print("")
    print("安装完成。首次使用请运行: python wechat_dual.py doctor")
    print("开机前请确认已完成 init / 两个 snapshot / 改名 config.orig / 创建 WeixinBlue.exe。")
    return 0


def cmd_uninstall():
    cfg = load_config()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            for name in AUTOSTART:
                full = AUTOSTART_PREFIX + name
                try:
                    winreg.DeleteValue(key, full)
                    print("removed autostart:", full)
                except FileNotFoundError:
                    print("absent:", full)
    except OSError as e:
        print("autostart cleanup error:", e)
    for acc in cfg["accounts"]:
        p = os.path.join(cfg["shortcut_dir"], acc["shortcut_name"])
        try:
            if os.path.isfile(p):
                os.remove(p)
                print("removed shortcut:", p)
        except OSError as e:
            print("shortcut cleanup error:", e)
    _stop_guards()
    print("托盘/任务栏守护已停止。凭证快照与 state/ 保留，未删除任何微信数据。")
    return 0


# --------------------------------------------------------------------------- #
# Status / main
# --------------------------------------------------------------------------- #
def cmd_status():
    print("config:", config_path())
    junction = config_junction_path()
    if os.path.lexists(junction):
        try:
            print("config junction target:", os.readlink(junction))
        except Exception as e:
            print("config junction read failed:", e)
    else:
        print("config junction target: <missing>")

    procs = running_multi_accounts()
    for key in account_keys():
        print("account %-6s pid=%s" % (key, procs.get(key, "-")))

    wins = wechat_windows()
    print("windows:")
    for win in wins:
        kind = "main" if is_main_win(win) else ("login" if is_login_win(win) else "other")
        print(
            "  hwnd=%s pid=%d %s %r %dx%d logical=%.0fx%.0f %s"
            % (hex(win.hwnd), win.pid, win.cls, win.title, win.width, win.height, win.lw, win.lh, kind)
        )
    print("guards:", ", ".join(_running_guards()) or "none")
    print("paused:", is_paused(), "idle_seconds: %.1f" % user_idle_seconds())


def cmd_whoami():
    live = detect_live_wxids()
    if not live:
        print("没有检测到已登录的微信主进程（--type= 辅助进程已忽略）")
        return
    for wxid, (pid, nm) in live.items():
        role = ""
        for acc in account_list():
            if acc.get("wxid") == wxid:
                role = "  -> config key=%s" % acc["key"]
        print("%s pid=%d wxid=%s%s" % (nm, pid, wxid, role))


def main():
    global CFG
    if len(sys.argv) < 2:
        print(__doc__)
        return
    cmd = sys.argv[1]
    args = sys.argv[2:]
    if cmd == "init":
        sys.exit(cmd_init(args))
    try:
        CFG = load_config()
    except ConfigError as e:
        print("CONFIG ERROR:", e)
        sys.exit(2)

    try:
        if cmd == "boot":
            ok = boot(login="--login" in args, force="--force" in args)
            sys.exit(0 if ok else 1)
        elif cmd == "stop":
            force = "--force" in args
            ok = graceful_close(8, force=True) if force else graceful_close(12)
            if not ok:
                if force:
                    print("部分微信进程仍未退出，请先手动退出微信后再试。")
                else:
                    print("微信没有在超时内优雅退出；不会自动强杀（避免破坏凭证）。可重试，或确认后运行: python wechat_dual.py stop --force")
                sys.exit(1)
            print("stopped")
        elif cmd == "start":
            key = args[0] if args and not args[0].startswith("--") else ""
            if not key:
                print("用法: python wechat_dual.py start <key>")
                sys.exit(2)
            try:
                account_by_key(key)
            except ConfigError as e:
                print(e)
                sys.exit(2)
            lock = acquire_boot_lock()
            if lock is False:
                log("start %s skipped: another boot/start is running" % key)
                print("另一个启动流程正在进行，已跳过")
                sys.exit(1)
            if lock is None:
                log("start %s failed: cannot create lock" % key)
                sys.exit(1)
            ok = False
            try:
                ok = start_account(key)
                if ok:
                    ensure_guards()
            except Exception as e:
                log("start %s ERROR:\n%s" % (key, traceback.format_exc()))
                print("启动失败:", e)
            finally:
                release_boot_lock(lock)
            sys.exit(0 if ok else 1)
        elif cmd == "enter":
            sys.exit(0 if auto_enter(30) else 1)
        elif cmd == "snapshot":
            try:
                snapshot_cred(args[0] if args else "")
            except Exception as e:
                print("ERROR:", e)
                sys.exit(1)
        elif cmd == "doctor":
            sys.exit(cmd_doctor())
        elif cmd == "status":
            cmd_status()
        elif cmd == "whoami":
            cmd_whoami()
        elif cmd == "pause":
            os.makedirs(CFG["state_dir"], exist_ok=True)
            open(pause_flag_path(), "w").close()
            print("paused:", pause_flag_path())
        elif cmd == "resume":
            if os.path.exists(pause_flag_path()):
                os.remove(pause_flag_path())
            print("resumed")
        elif cmd == "install":
            sys.exit(cmd_install())
        elif cmd == "uninstall":
            sys.exit(cmd_uninstall())
        else:
            print(__doc__)
            sys.exit(2)
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
