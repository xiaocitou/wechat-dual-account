# -*- coding: utf-8 -*-
"""WeChat 4.x dual-account launcher (Windows).

Design:
  * Each account has its own credential snapshot in state/creds/<key>/.
  * all_users/config is a directory junction switched to the target account
    right before its process starts.
  * Weixin.exe -> account "green"; WeixinBlue.exe -> account "blue".
  * Login windows are clicked with background PostMessage: no cursor movement,
    no foreground activation.
  * A global mutex prevents two shortcuts / boots from racing each other.

Commands:
  boot [--login] [--force]   Start both accounts (or fill the missing one)
  stop                       Gracefully close all WeChat processes
  start <account-key>        Start only one missing account
  enter                      Click "进入微信" on any visible login window
  snapshot <account-key>     Save live all_users/config credentials to state/creds/<key>
  status                     Read-only status report
  pause | resume             Create/remove the automation pause flag
"""
import ctypes
import ctypes.wintypes as w
import os
import subprocess
import sys
import time

import _winapi
import psutil
import win32con
import win32gui
import win32process

from common import (
    ROOT,
    ConfigError,
    config_path,
    load_config,
    log as write_log,
    pythonw,
    user_idle_seconds,
)

ICON_GUARD = "wechat_icons_guard.py"
TRAY_GUARD = "wechat_tray_guard.py"
BOOT_MUTEX_NAME = "WeChatDualAccount_BootLock"
STARTF_USESHOWWINDOW = 0x00000001
SW_SHOWNOACTIVATE = 4

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.GetTickCount.restype = w.DWORD
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, w.BOOL, w.LPCWSTR]
kernel32.CreateMutexW.restype = w.HANDLE

CFG = None


def log(msg):
    if CFG is not None:
        write_log(CFG, "boot.log", msg)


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


# --------------------------------------------------------------------------- #
# Config helpers
# --------------------------------------------------------------------------- #
def account_list():
    return CFG["accounts"]


def account_keys():
    return [a["key"] for a in account_list()]


def account_by_key(key):
    for a in account_list():
        if a["key"] == key:
            return a
    raise ConfigError("Unknown account key: " + str(key))


def account_by_exe_name(name):
    name = (name or "").lower()
    for a in account_list():
        if a["exe"].lower().endswith(os.path.basename(name)) or os.path.basename(a["exe"]).lower() == name:
            return a
    return None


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


# --------------------------------------------------------------------------- #
# Process helpers
# --------------------------------------------------------------------------- #
def proc_name(pid):
    try:
        return (psutil.Process(pid).name() or "").lower()
    except Exception:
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
    wxids = {a["wxid"]: a["key"] for a in account_list()}
    try:
        for f in psutil.Process(pid).open_files():
            s = str(f.path)
            for wxid, key in wxids.items():
                if wxid in s:
                    return key
    except Exception:
        pass
    return ""


def running_multi_accounts():
    """Return {account_key: pid} for root WeChat processes started with --multi."""
    names = wechat_exes()
    out = {}
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            name = (p.info["name"] or "").lower()
            cmd = p.info["cmdline"] or []
            if name in names and "--multi" in cmd:
                key = account_of_pid(p.info["pid"])
                if key:
                    out[key] = p.info["pid"]
        except Exception:
            pass
    return out


def wechat_windows():
    """Visible top-level WeChat windows: (hwnd, pid, cls, title, width, height, style)."""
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
            title = win32gui.GetWindowText(h)
            l, t, r, b = win32gui.GetWindowRect(h)
            if r - l <= 0 or b - t <= 0 or l < -10000 or t < -10000:
                return True  # skip Qt off-screen helper window
            style = win32gui.GetWindowLong(h, -16)
            res.append((h, pid, cls, title, r - l, b - t, style))
        except Exception:
            pass
        return True

    win32gui.EnumWindows(cb, None)
    return res


def is_login_win(win):
    _, _, cls, _, width, height, _ = win
    if not (cls.startswith("Qt") or cls.startswith("mmui::")):
        return False
    return width <= 500 and height <= 500


def is_main_win(win):
    _, _, cls, _, width, height, _ = win
    if not (cls.startswith("Qt") or cls.startswith("mmui::")):
        return False
    return width > 500 or height > 500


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


# --------------------------------------------------------------------------- #
# Credential junction
# --------------------------------------------------------------------------- #
def set_cred(key):
    """Point all_users/config at state/creds/<key> (works while WeChat is running)."""
    target = cred_dir(key)
    for need in ("global_config", "global_config.crc"):
        if not os.path.isfile(os.path.join(target, need)):
            raise RuntimeError(
                "Missing credential file %s. Run: python wechat_dual.py snapshot %s"
                % (os.path.join(target, need), key)
            )
    junction = config_junction_path()
    last_err = None
    for _ in range(12):
        try:
            if os.path.lexists(junction):
                if not os.path.isjunction(junction):
                    raise RuntimeError(
                        "all_users/config exists but is not a junction. "
                        "First run: quit WeChat completely, rename that directory to config.orig, then retry. Path: "
                        + junction
                    )
                os.rmdir(junction)
            _winapi.CreateJunction(target, junction)
            log("cred -> " + key)
            return True
        except FileNotFoundError as e:
            last_err = e
            time.sleep(0.3)
        except OSError as e:
            last_err = e
            time.sleep(0.4)
    raise RuntimeError("set_cred failed for %s: %r" % (key, last_err))


def snapshot_cred(key):
    """Copy live all_users/config credentials into state/creds/<key>."""
    account_by_key(key)
    live = config_junction_path()
    target = cred_dir(key)
    os.makedirs(target, exist_ok=True)
    copied = []
    for name in ("global_config", "global_config.crc"):
        src = os.path.join(live, name)
        if not os.path.isfile(src):
            raise RuntimeError("Missing live credential file: " + src)
        dst = os.path.join(target, name)
        with open(src, "rb") as rf, open(dst, "wb") as wf:
            wf.write(rf.read())
        copied.append(name)
    print("saved", key, "->", target, copied)


# --------------------------------------------------------------------------- #
# Spawn / click / close
# --------------------------------------------------------------------------- #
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
            if win[1] == pid:
                return win
        time.sleep(0.4)
    return None


def click_enter(hwnd):
    """Click the login button with background mouse messages (no cursor motion)."""
    try:
        import uiautomation as auto
    except Exception as e:
        log("uiautomation import failed: %r" % e)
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
                k in nm for k in ("进入微信", "登录", "进入", "Login")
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
        log("walk err %r" % e)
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


def auto_enter(expected=2, timeout=90):
    t0 = time.time()
    last = {}
    while time.time() - t0 < timeout:
        if is_paused():
            log("auto_enter paused by flag")
            return False
        wins = wechat_windows()
        mains = [x for x in wins if is_main_win(x)]
        logins = [x for x in wins if is_login_win(x)]
        if len(mains) >= expected and not logins:
            log("auto_enter OK: %d main windows" % len(mains))
            return True
        for win in logins:
            h = win[0]
            if time.time() - last.get(h, 0) < 2.5:
                continue
            last[h] = time.time()
            try:
                click_enter(h)
            except Exception as e:
                log("click err %r" % e)
            time.sleep(1.0)
        time.sleep(0.6)
    wins = wechat_windows()
    log(
        "auto_enter TIMEOUT mains=%d logins=%d"
        % (sum(1 for x in wins if is_main_win(x)), sum(1 for x in wins if is_login_win(x)))
    )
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


def graceful_close(timeout=10):
    """Ask WeChat to exit via the Windows session-end messages (WM_CLOSE only hides it)."""
    procs = wechat_procs()
    if not procs:
        return True
    for p in procs:
        for h in proc_windows(p["pid"]):
            try:
                win32gui.SendMessageTimeout(
                    h, win32con.WM_QUERYENDSESSION, 0, 0, 0x0002, 1500
                )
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
    if left:
        log("graceful close left %d procs, force kill" % len(left))
        for p in left:
            try:
                psutil.Process(p["pid"]).kill()
            except Exception:
                pass
        time.sleep(2.0)
    return not wechat_procs()


# --------------------------------------------------------------------------- #
# Start one / boot both
# --------------------------------------------------------------------------- #
def start_account(key, timeout=35):
    """Start one missing account without touching already-running accounts."""
    acc = account_by_key(key)
    procs = running_multi_accounts()
    if key in procs:
        log("%s already running pid=%d" % (key, procs[key]))
        return True
    set_cred(key)
    pid = spawn(acc["exe"])
    if not pid:
        return False
    if not wait_any_window(pid, 25):
        log("WARN %s window not detected (pid=%d)" % (key, pid))
        return False
    t0 = time.time()
    last_click = {}
    while time.time() - t0 < timeout:
        wins = [x for x in wechat_windows() if x[1] == pid]
        mains = [x for x in wins if is_main_win(x)]
        logins = [x for x in wins if is_login_win(x)]
        if mains and not logins:
            log("start_account OK: %s pid=%d" % (key, pid))
            return True
        for win in logins:
            h = win[0]
            if time.time() - last_click.get(h, 0) < 2.5:
                continue
            last_click[h] = time.time()
            try:
                click_enter(h)
            except Exception as e:
                log("click err %r" % e)
            time.sleep(1.0)
        time.sleep(0.6)
    log("start_account TIMEOUT %s pid=%d" % (key, pid))
    return False


def ensure_guards():
    env = dict(os.environ)
    env["WECHAT_DUAL_CONFIG"] = config_path()
    for script in (ICON_GUARD, TRAY_GUARD):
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
        return
    if lock is None:
        log("=== boot skipped: cannot create boot lock ===")
        return
    try:
        _boot(login, force)
    finally:
        release_boot_lock(lock)


def _boot(login=False, force=False):
    log("=== boot === idle=%.1fs login=%s force=%s" % (user_idle_seconds(), login, force))
    if not login and not force:
        if not wait_office_idle(6.0, 120.0):
            log("=== boot skipped (office first) ===")
            return

    existing = running_multi_accounts()
    if len(existing) >= len(account_list()):
        log("already online: " + ",".join("%s=%d" % kv for kv in sorted(existing.items())))
        ensure_guards()
        return

    if existing:
        # One account is already alive: only fill in the missing one.
        for key in account_keys():
            if key not in existing:
                log("starting missing account: " + key)
                start_account(key)
        ensure_guards()
        return

    if wechat_procs():
        log("closing residual instances (%d procs)" % len(wechat_procs()))
        graceful_close(8)

    # Spawn all accounts in order; each gets its own credential snapshot.
    pids = []
    for i, acc in enumerate(account_list()):
        set_cred(acc["key"])
        pid = spawn(acc["exe"])
        pids.append(pid)
        if pid and wait_any_window(pid, 25):
            log("%s login window up" % acc["key"])
        else:
            log("WARN %s window not detected" % acc["key"])
        if i + 1 < len(account_list()):
            time.sleep(2.0)

    ensure_guards()
    auto_enter(len(account_list()), 100)
    log("=== boot done ===")


def command_status():
    print("config:", os.path.join(ROOT, "config.json"))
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

    print("windows:")
    for h, pid, cls, title, width, height, _ in wechat_windows():
        print("  hwnd=%s pid=%d %s %r %dx%d" % (hex(h), pid, cls, title, width, height))

    guards = []
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            cmd = " ".join(p.info["cmdline"] or [])
            if ICON_GUARD in cmd or TRAY_GUARD in cmd:
                guards.append("%s(pid=%s)" % (p.info["name"], p.info["pid"]))
        except Exception:
            pass
    print("guards:", ", ".join(guards) or "none")
    print("paused:", is_paused(), "idle_seconds: %.1f" % user_idle_seconds())


def main():
    global CFG
    if len(sys.argv) < 2:
        print(__doc__)
        return
    cmd = sys.argv[1]
    args = sys.argv[2:]
    try:
        CFG = load_config()
    except ConfigError as e:
        print("CONFIG ERROR:", e)
        sys.exit(2)

    if cmd == "boot":
        boot(login="--login" in args, force="--force" in args)
    elif cmd == "stop":
        graceful_close(8)
    elif cmd == "start":
        key = args[0] if args else ""
        lock = acquire_boot_lock()
        if lock is False:
            log("start %s skipped: another boot/start is running" % key)
            return
        if lock is None:
            log("start %s failed: cannot create lock" % key)
            sys.exit(1)
        ok = False
        try:
            ok = start_account(key)
            if ok:
                ensure_guards()
        finally:
            release_boot_lock(lock)
        sys.exit(0 if ok else 1)
    elif cmd == "enter":
        auto_enter(len(account_list()), 30)
    elif cmd == "snapshot":
        snapshot_cred(args[0] if args else "")
    elif cmd == "status":
        command_status()
    elif cmd == "pause":
        os.makedirs(CFG["state_dir"], exist_ok=True)
        open(pause_flag_path(), "w").close()
        print("paused:", pause_flag_path())
    elif cmd == "resume":
        if os.path.exists(pause_flag_path()):
            os.remove(pause_flag_path())
        print("resumed")
    else:
        print(__doc__)
        sys.exit(2)


if __name__ == "__main__":
    main()
