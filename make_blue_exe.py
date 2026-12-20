# -*- coding: utf-8 -*-
"""Create WeixinBlue.exe as a copy of Weixin.exe with green icon resources recolored blue.

Both executables stay in the same directory, so they load the same version DLLs and
share the same data directory.  Recoloring is optional (the icon guards override the
icons anyway); if pefile is missing this script still makes a plain copy.

Usage:
  python make_blue_exe.py --src "C:\\...\\Weixin\\Weixin.exe" --dst "C:\\...\\Weixin\\WeixinBlue.exe"
"""
import argparse
import os
import shutil
import struct

RT_ICON = 3


def blue_dib(src_dib):
    hdr_size, width, hb, _planes, bpp = struct.unpack_from("<IiiHH", src_dib, 0)
    height = abs(hb)
    if bpp != 32 or width <= 0 or width > 256 or height > 256:
        return None
    out = bytearray(src_dib)
    px_off = hdr_size
    count = width * height * 4
    buf = bytearray(src_dib[px_off:px_off + count])
    for i in range(0, len(buf), 4):
        b, g, r, a = buf[i], buf[i + 1], buf[i + 2], buf[i + 3]
        if g > r + 20 and g > b + 20:
            buf[i], buf[i + 1], buf[i + 2] = g, b, r
    out[px_off:px_off + count] = buf
    return bytes(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, help="path to original Weixin.exe")
    ap.add_argument("--dst", required=True, help="path to new WeixinBlue.exe")
    args = ap.parse_args()
    src = os.path.abspath(args.src)
    dst = os.path.abspath(args.dst)
    if os.path.normcase(src) == os.path.normcase(dst):
        raise SystemExit("src and dst must be different files")
    if not os.path.isfile(src):
        raise SystemExit("source not found: " + src)
    if os.path.dirname(src).lower() != os.path.dirname(dst).lower():
        raise SystemExit("dst must be in the same directory as src (WeChat requires version DLLs beside the exe)")
    try:
        shutil.copy2(src, dst)
    except PermissionError:
        raise SystemExit(
            "Permission denied writing %s.\n"
            "Close WeChat first and run this command from an elevated terminal "
            "(right-click Terminal -> Run as administrator)." % dst
        )
    try:
        import pefile
    except ImportError:
        print("pefile not installed; plain copy created:", dst)
        print("(guards still distinguish taskbar and tray icons, so this is fine)")
        return
    data = bytearray(open(dst, "rb").read())
    pe = pefile.PE(data=bytes(data), fast_load=True)
    pe.parse_data_directories()
    changed = []
    for entry in pe.DIRECTORY_ENTRY_RESOURCE.entries:
        if entry.id != RT_ICON:
            continue
        for name in entry.directory.entries:
            for lang in name.directory.entries:
                rva = lang.data.struct.OffsetToData
                size = lang.data.struct.Size
                off = pe.get_offset_from_rva(rva)
                raw = bytes(data[off:off + size])
                recolor = blue_dib(raw)
                if recolor:
                    data[off:off + size] = recolor
                    changed.append(name.id)
    with open(dst, "wb") as f:
        f.write(data)
    print("icon resources recolored:", changed)
    print("written:", dst, os.path.getsize(dst), "bytes")


if __name__ == "__main__":
    main()
