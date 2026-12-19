# -*- coding: utf-8 -*-
"""Notification-area (tray) colored icon guard for WeChat dual instances.

WeChat 4.x draws its own tray icons, so external NIM_MODIFY / resource patching
does not recolor them.  This guard:
  1. hides the two original WeChat tray buttons via ToolbarWindow32/TB_HIDEBUTTON;
  2. registers two colored icons with Shell_NotifyIconW (one per account);
  3. on left click, restores the matching account's main window (including
     WeChat's odd "minimized to tray" state at (-25600, -25600) 159x27);
  4. if the account process is not running, launches it in the background via
     `wechat_dual.py start <key>`.
"""
import ctypes
import ctypes.wintypes as wt
import os
import sys
import time
import subprocess

import psutil
import win32api
import win32con
import win32error
import win32event
import win32gui
import win32process

from common import ROOT, ConfigError, load_config, log, pythonw

MUTEX_NAME = "WeChatDualAccount_TrayGuard"
WINDOW_CLASS = "WeChatDualTrayGuardWindow"

NIM_ADD = 0
NIM_MODIFY = 3
NIM_DELETE = 2
NIF_MESSAGE = 1
NIF_ICON = 2
NIF_TIP = 4
WM_APP_TRAY = win32con.WM_APP + 100
TB_GETBUTTON = 0x417
TB_BUTTONCOUNT = 0x418
TB_HIDEBUTTON = 0x404


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD), ("Data4", wt.BYTE * 8)
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT), ("uFlags", wt.UINT),
        ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON), ("szTip", wt.WCHAR * 128),
        ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD), ("szInfo", wt.WCHAR * 256),
        ("uTimeoutOrVersion", wt.UINT), ("szInfoTitle", wt.WCHAR * 64),
        ("dwInfoFlags", wt.DWORD), ("guidItem", GUID), ("hBalloonIcon", wt.HICON),
    ]


class TB(ctypes.Structure):
    _fields_ = [
        ("iBitmap", ctypes.c_int), ("idCommand", ctypes.c_int), ("fsState", ctypes.c_byte),
        ("fsStyle", ctypes.c_byte), ("bReserved", ctypes.c_int),
        ("dwData", ctypes.c_uint64), ("iString", ctypes.c_int64),
    ]


k32 = ctypes.windll.kernel32
u32 = ctypes.windll.user32
k32.OpenProcess.restype = ctypes.c_void_p
k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
k32.VirtualAllocEx.restype = ctypes.c_void_p
k32.VirtualAllocEx.argtypes = [
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint32
]
k32.ReadProcessMemory.argtypes = [
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)
]
k32.VirtualFreeEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32]


def shell_notify(action, nid):
    return ctypes.windll.shell32.Shell_NotifyIconW(action, ctypes.byref(nid))


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    try:
        cfg = load_config()
    except ConfigError as e:
        print("CONFIG ERROR:", e)
        sys.exit(2)

    mutex = win32event.CreateMutex(None, True, MUTEX_NAME)
    if win32api.GetLastError() == win32error.ERROR_ALREADY_EXISTS:
        sys.exit(0)

    accounts = cfg["accounts"]
    pyw = pythonw(cfg)
    state = {"hwnd": None, "icons": {}, "added": False, "last_hide": 0.0}
    taskbar_created_msg = win32gui.RegisterWindowMessage("TaskbarCreated")
    WM_TASKBARCREATED = taskbar_created_msg
    WM_TIMER = win32con.WM_TIMER

    def account_of_pid(pid):
        try:
            files = psutil.Process(pid).open_files()
        except Exception:
            return ""
        joined = " ".join(str(f.path) for f in files)
        for a in accounts:
            if a["wxid"] in joined:
                return a["key"]
        return ""

    def toolbars():
        out = []
        root = win32gui.FindWindow("Shell_TrayWnd", None)

        def cb(h, _):
            if win32gui.GetClassName(h) == "ToolbarWindow32":
                out.append(h)

        if root:
            win32gui.EnumChildWindows(root, cb, None)
        overflow = win32gui.FindWindow("NotifyIconOverflowWindow", None)
        if overflow:
            win32gui.EnumChildWindows(overflow, cb, None)
        return out

    def hide_original_icons():
        hidden = 0
        for tb in toolbars():
            count = u32.SendMessageW(tb, TB_BUTTONCOUNT, 0, 0)
            if not count:
                continue
            _, explorer_pid = win32process.GetWindowThreadProcessId(tb)
            hp = k32.OpenProcess(0x1F0FFF, False, explorer_pid)
            if not hp:
                continue
            buf = k32.VirtualAllocEx(hp, None, 256, 0x1000, 0x4)
            try:
                for i in range(count):
                    u32.SendMessageTimeoutW(
                        tb, TB_GETBUTTON, i, buf, 0x2, 1000, ctypes.byref(wt.DWORD())
                    )
                    raw = ctypes.create_string_buffer(64)
                    k32.ReadProcessMemory(hp, ctypes.c_void_p(buf), raw, 32, None)
                    button = TB.from_buffer_copy(raw.raw[:32])
                    if not button.dwData:
                        continue
                    data = ctypes.create_string_buffer(80)
                    k32.ReadProcessMemory(hp, ctypes.c_void_p(button.dwData), data, 80, None)
                    hwnd = int.from_bytes(data.raw[:8], "little")
                    if not hwnd:
                        continue
                    _, owner = win32process.GetWindowThreadProcessId(hwnd)
                    if owner and account_of_pid(owner):
                        if not (button.fsState & 0x08):
                            u32.SendMessageW(tb, TB_HIDEBUTTON, button.idCommand, 1)
                            hidden += 1
            finally:
                k32.VirtualFreeEx(hp, ctypes.c_void_p(buf), 0, 0x8000)
                k32.CloseHandle(hp)
        state["last_hide"] = time.time()
        return hidden

    def find_window(account_key):
        acc = next(a for a in accounts if a["key"] == account_key)
        wxid = acc["wxid"]
        candidates = []
        for p in psutil.process_iter(["pid", "name"]):
            exe_names = {os.path.basename(a["exe"]).lower() for a in accounts}
            if (p.info["name"] or "").lower() not in exe_names:
                continue
            try:
                joined = " ".join(str(f.path) for f in psutil.Process(p.info["pid"]).open_files())
            except Exception:
                joined = ""
            if wxid not in joined:
                continue

            def cb(h, _):
                try:
                    _, pid = win32process.GetWindowThreadProcessId(h)
                    if pid == p.info["pid"] and win32gui.GetClassName(h) == "Qt51514QWindowIcon":
                        l, t, r, b = win32gui.GetWindowRect(h)
                        candidates.append((abs(r - l) * abs(b - t), h))
                except Exception:
                    pass

            win32gui.EnumWindows(cb, None)
        if candidates:
            # Do not require IsWindowVisible: WeChat's hidden-to-tray main window is
            # technically visible + iconic at (-25600, -25600). Pick the largest one.
            candidates.sort(reverse=True)
            return candidates[0][1]
        return None

    def log_event(msg):
        log(cfg, "tray_guard.log", msg)

    def activate(account_key):
        h = find_window(account_key)
        if not h:
            log_event("activate %s: window/process missing, launching" % account_key)
            try:
                env = dict(os.environ)
                env["WECHAT_DUAL_CONFIG"] = os.path.join(ROOT, "config.json")
                subprocess.Popen(
                    [pyw, os.path.join(ROOT, "wechat_dual.py"), "start", account_key],
                    cwd=ROOT, env=env, creationflags=0x08000000,
                )
            except Exception as e:
                log_event("activate %s launch failed: %r" % (account_key, e))
            return
        log_event("activate %s: hwnd=%s" % (account_key, hex(h)))
        if win32gui.IsIconic(h):
            win32gui.ShowWindow(h, win32con.SW_RESTORE)
        else:
            win32gui.ShowWindow(h, win32con.SW_SHOW)
        try:
            win32gui.BringWindowToTop(h)
        except Exception:
            pass
        try:
            win32gui.SetForegroundWindow(h)
        except Exception:
            try:
                win32gui.SetWindowPos(
                    h, win32con.HWND_TOPMOST, 0, 0, 0, 0,
                    win32con.SWP_NOMOVE | win32con.SWP_NOSIZE,
                )
                win32gui.SetWindowPos(
                    h, win32con.HWND_NOTOPMOST, 0, 0, 0, 0,
                    win32con.SWP_NOMOVE | win32con.SWP_NOSIZE,
                )
            except Exception:
                pass

    def add_icons():
        hwnd = state["hwnd"]
        if not hwnd or not win32gui.IsWindow(hwnd):
            return False
        ok = True
        for a in accounts:
            icon_path = a["icon"]
            if icon_path not in state["icons"]:
                state["icons"][icon_path] = win32gui.LoadImage(
                    0, icon_path, win32con.IMAGE_ICON, 16, 16,
                    win32con.LR_LOADFROMFILE | win32con.LR_DEFAULTSIZE,
                )
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = hwnd
            nid.uID = a["uid"]
            nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            nid.uCallbackMessage = WM_APP_TRAY
            nid.hIcon = state["icons"][icon_path]
            nid.szTip = a["tray_tip"]
            shell_notify(NIM_DELETE, nid)
            r = shell_notify(NIM_ADD, nid)
            log_event("%s add=%s err=%s" % (a["key"], r, win32api.GetLastError()))
            ok = ok and bool(r)
        state["added"] = ok
        return ok

    def remove_icons():
        for a in accounts:
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = state["hwnd"]
            nid.uID = a["uid"]
            shell_notify(NIM_DELETE, nid)

    def on_tray(wparam, lparam):
        event = lparam & 0xFFFF
        if event in (win32con.WM_LBUTTONUP, win32con.WM_LBUTTONDBLCLK, win32con.WM_RBUTTONUP):
            for a in accounts:
                if wparam == a["uid"]:
                    activate(a["key"])
                    break

    def wndproc(hwnd, msg, wparam, lparam):
        if msg == WM_TASKBARCREATED:
            add_icons()
            hide_original_icons()
            return 0
        if msg == WM_APP_TRAY:
            on_tray(wparam, lparam)
            return 0
        if msg == WM_TIMER:
            if time.time() - state["last_hide"] > 4:
                hide_original_icons()
            if not state["added"]:
                add_icons()
            return 0
        if msg == win32con.WM_DESTROY:
            remove_icons()
            win32gui.PostQuitMessage(0)
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    wc = win32gui.WNDCLASS()
    wc.lpfnWndProc = wndproc
    wc.hInstance = win32api.GetModuleHandle(None)
    wc.lpszClassName = WINDOW_CLASS
    try:
        win32gui.RegisterClass(wc)
    except win32gui.error:
        pass
    hwnd = win32gui.CreateWindow(
        WINDOW_CLASS, "WeChatDualTrayGuard", 0, 0, 0, 0, 0, 0,
        win32api.GetModuleHandle(None), None,
    )
    if not hwnd:
        raise RuntimeError("create guard window failed")
    state["hwnd"] = hwnd
    add_icons()
    hide_original_icons()
    ctypes.windll.user32.SetTimer(hwnd, 1, 2000, None)
    win32gui.PumpMessages()


if __name__ == "__main__":
    main()
