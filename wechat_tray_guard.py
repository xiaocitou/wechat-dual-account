# -*- coding: utf-8 -*-
"""Notification-area (tray) colored icon guard for WeChat dual instances.

WeChat 4.x draws its own tray icons, so external NIM_MODIFY / exe resource
patching does not recolor them.  Wrapping/replacing them with a substitute
Shell_NotifyIcon icon loses the native left/right-click behaviour (right-click
menu, hover tip, "open/hide window" logic) and is unreliable because of
Windows foreground-window restrictions.

Instead this guard keeps WeChat's original tray icons and only swaps the
bitmap inside Explorer's toolbar image list for the account(s) that configure
`tray_icon`:
  - account without `tray_icon` (e.g. green): original WeChat icon untouched;
  - account with `tray_icon` (e.g. blue): its icon slot is replaced in-place
    with the configured ICO via a remote `ImageList_ReplaceIcon` call, so
    left click, right-click menu and tooltip are all handled natively by
    WeChat itself;
  - every few seconds the guard re-checks and re-applies the recolor, so an
    Explorer/WeChat icon refresh does not revert it.

Usage:
  pythonw wechat_tray_guard.py run    # background guard (called by logon autostart)
  pythonw wechat_tray_guard.py once   # recolor once, then exit
  pythonw wechat_tray_guard.py stop   # ask a running guard to exit
"""
import ctypes
import ctypes.wintypes as wt
import os
import struct
import sys
import time

import psutil
import win32api
import win32con
import win32event
import winerror
import win32gui
import win32process

from common import ConfigError, load_config, log

MUTEX_NAME = "WeChatDualAccount_TrayGuard"
WINDOW_CLASS = "WeChatDualTrayGuardWindow"
RUN_NAME = "WeChatDualAccount_TrayGuard"

TB_GETBUTTON = 0x417
TB_BUTTONCOUNT = 0x418
TB_GETIMAGELIST = 0x431
TB_HIDEBUTTON = 0x404
TRAY_WINDOW_KEYWORD = "TrayIconMessageWindow"
REAPPLY_INTERVAL = 6.0


def is_tray_class(cls):
    # Tolerate Qt version changes across WeChat builds (e.g. Qt51514WxTray...).
    return cls.startswith("Qt") and TRAY_WINDOW_KEYWORD in cls

k32 = ctypes.windll.kernel32
u32 = ctypes.windll.user32
k32.OpenProcess.restype = ctypes.c_void_p
k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
k32.VirtualAllocEx.restype = ctypes.c_void_p
k32.VirtualAllocEx.argtypes = [
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint32
]
k32.WriteProcessMemory.argtypes = [
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
    ctypes.POINTER(ctypes.c_size_t),
]
k32.ReadProcessMemory.argtypes = [
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
    ctypes.POINTER(ctypes.c_size_t),
]
k32.CreateRemoteThread.restype = ctypes.c_void_p
k32.CreateRemoteThread.argtypes = [
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p,
    ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
]
k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
k32.VirtualFreeEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32]
k32.GetProcAddress.restype = ctypes.c_void_p
k32.GetProcAddress.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
u32.SendMessageW.restype = ctypes.c_ssize_t
u32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
u32.SendMessageTimeoutW.argtypes = [
    wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT,
    ctypes.POINTER(ctypes.c_size_t),
]
u32.SendMessageTimeoutW.restype = ctypes.c_ssize_t


class TB(ctypes.Structure):
    _fields_ = [
        ("iBitmap", ctypes.c_int), ("idCommand", ctypes.c_int),
        ("fsState", ctypes.c_byte), ("fsStyle", ctypes.c_byte),
        ("bReserved", ctypes.c_int), ("dwData", ctypes.c_uint64),
        ("iString", ctypes.c_int64),
    ]


CFG = None
ACCOUNTS = []
RECOLOR = {}
_hwnd = None
WM_TASKBARCREATED = 0
_pid_acct = {}
_func_cache = {}
_state = {}
_last_error_log = [0.0]


def log_event(msg):
    if CFG is not None:
        log(CFG, "tray_guard.log", msg)


def _log_throttled(msg):
    now = time.time()
    if now - _last_error_log[0] >= 10.0:
        _last_error_log[0] = now
        log_event(msg)


def _exe_names():
    return {os.path.basename(a["exe"]).lower() for a in ACCOUNTS}


def account_of_pid(pid):
    if pid in _pid_acct:
        return _pid_acct[pid]
    acct = ""
    try:
        for f in psutil.Process(pid).open_files():
            s = str(f.path)
            for a in ACCOUNTS:
                if a["wxid"] in s:
                    acct = a["key"]
                    break
            if acct:
                break
    except Exception:
        pass
    if not acct:
        try:
            nm = (psutil.Process(pid).name() or "").lower()
            for a in ACCOUNTS:
                if nm == os.path.basename(a["exe"]).lower():
                    acct = a["key"]
                    break
        except Exception:
            pass
    _pid_acct[pid] = acct
    return acct


def toolbars():
    out = []
    root = win32gui.FindWindow("Shell_TrayWnd", None)
    if not root:
        return out

    def cb(h, _):
        try:
            if win32gui.GetClassName(h) == "ToolbarWindow32":
                out.append(h)
        except Exception:
            pass

    win32gui.EnumChildWindows(root, cb, None)
    ov = win32gui.FindWindow("NotifyIconOverflowWindow", None)
    if ov:
        win32gui.EnumChildWindows(ov, cb, None)
    return out


def enumerate_entries():
    """Return WeChat's own tray entries keyed by account key."""
    found = {}
    for tb in toolbars():
        cnt = u32.SendMessageW(tb, TB_BUTTONCOUNT, 0, 0)
        if not cnt:
            continue
        _, epid = win32process.GetWindowThreadProcessId(tb)
        hp = k32.OpenProcess(0x1F0FFF, False, epid)
        if not hp:
            continue
        buf = k32.VirtualAllocEx(hp, None, 256, 0x1000, 0x4)
        try:
            himl = u32.SendMessageW(tb, TB_GETIMAGELIST, 0, 0) & 0xFFFFFFFFFFFFFFFF
            for i in range(cnt):
                u32.SendMessageTimeoutW(
                    tb, TB_GETBUTTON, i, buf, 0x2, 1000,
                    ctypes.byref(ctypes.c_size_t()),
                )
                raw = ctypes.create_string_buffer(64)
                k32.ReadProcessMemory(hp, ctypes.c_void_p(buf), raw, 32, None)
                t = TB.from_buffer_copy(raw.raw[:32])
                if not t.dwData:
                    continue
                d = ctypes.create_string_buffer(80)
                k32.ReadProcessMemory(hp, ctypes.c_void_p(t.dwData), d, 80, None)
                hwnd = int.from_bytes(d.raw[:8], "little")
                if not hwnd or not win32gui.IsWindow(hwnd):
                    continue
                try:
                    cls = win32gui.GetClassName(hwnd)
                except Exception:
                    continue
                # Only accept WeChat's own tray message window, ignore substitutes.
                if not is_tray_class(cls):
                    continue
                _, owner = win32process.GetWindowThreadProcessId(hwnd)
                acct = account_of_pid(owner)
                if not acct:
                    continue
                was_hidden = bool(t.fsState & 0x08)
                if was_hidden and t.idCommand:
                    # Restore icons hidden by older substitute-icon versions.
                    u32.SendMessageW(tb, TB_HIDEBUTTON, t.idCommand, 0)
                found[acct] = {
                    "tb": tb, "bitmap": t.iBitmap, "cmd": t.idCommand,
                    "himl": himl, "epid": epid, "hwnd": hwnd,
                    "hidden": was_hidden,
                }
        finally:
            k32.VirtualFreeEx(hp, ctypes.c_void_p(buf), 0, 0x8000)
            k32.CloseHandle(hp)
    return found


def pe_export_rva(path, name):
    with open(path, "rb") as f:
        data = f.read()
    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    if data[e_lfanew:e_lfanew + 4] != b"PE\0\0":
        raise ValueError("bad PE")
    coff = e_lfanew + 4
    nsec = struct.unpack_from("<H", data, coff + 2)[0]
    size_opt = struct.unpack_from("<H", data, coff + 16)[0]
    opt = coff + 20
    if struct.unpack_from("<H", data, opt)[0] != 0x20b:
        raise ValueError("not PE32+")
    exp_rva = struct.unpack_from("<I", data, opt + 112)[0]
    secs = []
    so = opt + size_opt
    for i in range(nsec):
        vsize, vaddr, rsize, rptr = struct.unpack_from("<IIII", data, so + i * 40 + 8)
        secs.append((vaddr, vsize, rptr, rsize))

    def rva2off(rva):
        for vaddr, vsize, rptr, rsize in secs:
            if vaddr <= rva < vaddr + max(vsize, rsize):
                return rptr + (rva - vaddr)
        raise ValueError("bad rva")

    ed = rva2off(exp_rva)
    nnames = struct.unpack_from("<I", data, ed + 24)[0]
    funcs_rva, names_rva, ords_rva = struct.unpack_from("<III", data, ed + 28)
    funcs = rva2off(funcs_rva)
    names = rva2off(names_rva)
    ords = rva2off(ords_rva)
    for i in range(nnames):
        nr = struct.unpack_from("<I", data, names + i * 4)[0]
        no = rva2off(nr)
        s = data[no:data.find(b"\0", no)].decode("ascii", "ignore")
        if s == name:
            ordi = struct.unpack_from("<H", data, ords + i * 2)[0]
            return struct.unpack_from("<I", data, funcs + ordi * 4)[0]
    raise KeyError(name)


def remote_module(pid, dllname):
    addrs = []
    paths = []
    for m in psutil.Process(pid).memory_maps(grouped=False):
        mp = (m.path or "").replace("/", "\\")
        if mp.lower().endswith("\\" + dllname.lower()):
            addrs.append(int(m.addr.split("-")[0], 16))
            paths.append(mp)
    if not addrs:
        raise RuntimeError("module not found: " + dllname)
    clean = None
    for p in paths:
        if p.startswith("\\\\?\\"):
            p = p[4:]
        if os.path.exists(p):
            clean = p
            break
    if not clean:
        raise RuntimeError("module path unreadable: " + dllname)
    return min(addrs), clean


def _remote_funcs(epid):
    cached = _func_cache.get(epid)
    if cached:
        return cached
    cbase, cpath = remote_module(epid, "comctl32.dll")
    ubase, upath = remote_module(epid, "user32.dll")
    funcs = (
        cbase + pe_export_rva(cpath, "ImageList_ReplaceIcon"),
        ubase + pe_export_rva(upath, "LoadImageW"),
        ubase + pe_export_rva(upath, "DestroyIcon"),
    )
    _func_cache[epid] = funcs
    return funcs


def build_shellcode(path_addr, himl, index, loadimage, replace, destroyicon, out_addr):
    b = bytearray()
    b += b"\x53"                                     # push rbx
    b += b"\x48\x83\xEC\x30"                         # sub rsp, 0x30
    b += b"\x31\xC9"                                 # xor ecx, ecx
    b += b"\x48\xBA" + struct.pack("<Q", path_addr)  # mov rdx, path
    b += b"\x41\xB8\x01\x00\x00\x00"                 # mov r8d, IMAGE_ICON
    b += b"\x45\x31\xC9"                             # xor r9d, r9d
    b += b"\x48\xC7\x44\x24\x20\x00\x00\x00\x00"     # [rsp+0x20] = 0
    b += b"\x48\xC7\x44\x24\x28\x10\x00\x00\x00"     # [rsp+0x28] = LR_LOADFROMFILE
    b += b"\x48\xB8" + struct.pack("<Q", loadimage)
    b += b"\xFF\xD0"                                 # call LoadImageW
    b += b"\x48\x89\xC3"                             # mov rbx, rax (hicon)
    b += b"\x48\xB9" + struct.pack("<Q", himl)       # mov rcx, himl
    b += b"\x48\xBA" + struct.pack("<Q", index)      # mov rdx, index
    b += b"\x4C\x8B\xC3"                             # mov r8, rbx
    b += b"\x48\xB8" + struct.pack("<Q", replace)
    b += b"\xFF\xD0"                                 # call ImageList_ReplaceIcon
    b += b"\x48\xB9" + struct.pack("<Q", out_addr)
    b += b"\x89\x01"                                 # mov [rcx], eax
    b += b"\x48\x89\xD9"                             # mov rcx, rbx
    b += b"\x48\xB8" + struct.pack("<Q", destroyicon)
    b += b"\xFF\xD0"                                 # call DestroyIcon
    b += b"\x48\x83\xC4\x30"                         # add rsp, 0x30
    b += b"\x5B"                                     # pop rbx
    b += b"\xC3"                                     # ret
    return bytes(b)


def apply_recolor(entry, ico_path):
    if not ico_path or not os.path.isfile(ico_path):
        return -1
    epid = entry["epid"]
    himl = entry["himl"]
    bitmap = entry["bitmap"]
    if bitmap < 0 or not himl:
        return -1
    try:
        replace, loadimage, destroyicon = _remote_funcs(epid)
    except Exception as e:
        _log_throttled("remote funcs failed: %r" % (e,))
        return -1
    hp = k32.OpenProcess(0x1F0FFF, False, epid)
    if not hp:
        return -1
    try:
        path = (ico_path + "\x00").encode("utf-16le")
        path_addr = k32.VirtualAllocEx(hp, None, len(path), 0x3000, 0x04)
        out_addr = k32.VirtualAllocEx(hp, None, 64, 0x3000, 0x04)
        if not path_addr or not out_addr:
            return -1
        code = build_shellcode(
            path_addr, himl, bitmap, loadimage, replace, destroyicon, out_addr
        )
        code_addr = k32.VirtualAllocEx(hp, None, len(code), 0x3000, 0x40)
        if not code_addr:
            return -1
        for addr, buf in [(path_addr, path), (out_addr, bytes(64)), (code_addr, code)]:
            if not k32.WriteProcessMemory(
                hp, ctypes.c_void_p(addr), ctypes.c_char_p(buf), len(buf), None
            ):
                return -1
        th = k32.CreateRemoteThread(
            hp, None, 0, ctypes.c_void_p(code_addr), None, 0, None
        )
        if not th:
            return -1
        k32.WaitForSingleObject(th, 5000)
        k32.CloseHandle(th)
        ob = ctypes.create_string_buffer(8)
        k32.ReadProcessMemory(hp, ctypes.c_void_p(out_addr), ob, 8, None)
        res = int.from_bytes(ob.raw[:4], "little", signed=True)
        for a in (path_addr, out_addr, code_addr):
            k32.VirtualFreeEx(hp, ctypes.c_void_p(a), 0, 0x8000)
        if res >= 0 and win32gui.IsWindow(entry["tb"]):
            try:
                win32gui.InvalidateRect(entry["tb"], None, True)
            except Exception:
                pass
        return res
    except Exception as e:
        _log_throttled("recolor error: %r" % (e,))
        return -1
    finally:
        k32.CloseHandle(hp)


def _prune_caches():
    names = {os.path.basename(a["exe"]).lower() for a in ACCOUNTS}
    for pid in list(_pid_acct):
        try:
            p = psutil.Process(pid)
            if (p.name() or "").lower() not in names or not p.is_running():
                _pid_acct.pop(pid, None)
        except Exception:
            _pid_acct.pop(pid, None)
    for pid in list(_func_cache):
        if not psutil.pid_exists(pid):
            _func_cache.pop(pid, None)


def tick():
    _prune_caches()
    try:
        entries = enumerate_entries()
    except Exception as e:
        _log_throttled("enumerate failed: %r" % (e,))
        return
    now = time.time()
    for acct, entry in entries.items():
        if entry["hidden"]:
            log_event("unhide %s hwnd=%s" % (acct, hex(entry["hwnd"])))
        ico = RECOLOR.get(acct)
        if not ico:
            continue
        if not os.path.isfile(ico):
            _log_throttled("tray_icon missing: %s" % ico)
            continue
        key = (entry["epid"], entry["hwnd"], entry["tb"], entry["bitmap"], entry["himl"])
        st = _state.get(acct)
        need = (
            st is None or st.get("key") != key
            or now - st.get("time", 0.0) >= REAPPLY_INTERVAL
        )
        if not need:
            continue
        res = apply_recolor(entry, ico)
        if res >= 0:
            changed = st is None or st.get("key") != key
            _state[acct] = {"key": key, "time": now}
            if changed:
                log_event(
                    "recolor %s: entry=%s bitmap=%d himl=%s result=%d"
                    % (acct, hex(entry["tb"]), entry["bitmap"], hex(entry["himl"]), res)
                )
        else:
            _state[acct] = {"key": key, "time": now - REAPPLY_INTERVAL + 1.0}
            _log_throttled(
                "recolor %s failed: tb=%s bitmap=%d himl=%s"
                % (acct, hex(entry["tb"]), entry["bitmap"], hex(entry["himl"]))
            )


def wndproc(hwnd, msg, wparam, lparam):
    if msg == WM_TASKBARCREATED:
        _state.clear()
        _func_cache.clear()
        _pid_acct.clear()
        tick()
        return 0
    if msg == win32con.WM_TIMER:
        tick()
        return 0
    if msg == win32con.WM_CLOSE:
        win32gui.DestroyWindow(hwnd)
        return 0
    if msg == win32con.WM_DESTROY:
        win32gui.PostQuitMessage(0)
        return 0
    return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)


def _create_window():
    wc = win32gui.WNDCLASS()
    wc.lpfnWndProc = wndproc
    wc.hInstance = win32api.GetModuleHandle(None)
    wc.lpszClassName = WINDOW_CLASS
    try:
        win32gui.RegisterClass(wc)
    except win32gui.error:
        pass
    hwnd = win32gui.CreateWindow(
        WINDOW_CLASS, "WeChatDualTrayGuard", 0, 0, 0, 0, 0, 0, 0,
        win32api.GetModuleHandle(None), None,
    )
    if not hwnd:
        raise RuntimeError("create guard window failed")
    return hwnd


def run_once():
    global _hwnd, WM_TASKBARCREATED
    WM_TASKBARCREATED = win32gui.RegisterWindowMessage("TaskbarCreated")
    _hwnd = _create_window()
    try:
        tick()
    finally:
        win32gui.DestroyWindow(_hwnd)
        _hwnd = None


def run():
    global _hwnd, WM_TASKBARCREATED
    mutex = win32event.CreateMutex(None, True, MUTEX_NAME)
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        return
    try:
        WM_TASKBARCREATED = win32gui.RegisterWindowMessage("TaskbarCreated")
        _hwnd = _create_window()
        tick()
        ctypes.windll.user32.SetTimer(_hwnd, 1, 1000, None)
        win32gui.PumpMessages()
    finally:
        try:
            mutex.Close()
        except Exception:
            pass


def stop_running():
    h = ctypes.windll.user32.FindWindowW(WINDOW_CLASS, None)
    if h:
        ctypes.windll.user32.PostMessageW(h, win32con.WM_CLOSE, 0, 0)
        return True
    return False


def main():
    global CFG, ACCOUNTS, RECOLOR
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "stop":
        print("stopped" if stop_running() else "not running")
        return
    if sys.maxsize <= 2 ** 32:
        print("ERROR: 64-bit Python is required for native tray recoloring")
        sys.exit(2)
    try:
        CFG = load_config()
    except ConfigError as e:
        print("CONFIG ERROR:", e)
        sys.exit(2)
    ACCOUNTS = CFG["accounts"]
    RECOLOR = {
        a["key"]: a["tray_icon"] for a in ACCOUNTS if a.get("tray_icon")
    }
    if cmd == "once":
        run_once()
    else:
        run()


if __name__ == "__main__":
    main()
