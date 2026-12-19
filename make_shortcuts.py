# -*- coding: utf-8 -*-
"""Create two desktop shortcuts: each uses its account's colored icon and launches
`wechat_dual.py boot --force`. Both shortcuts can be clicked safely thanks to the
global boot mutex.

Requires: pywin32 (win32com.client).  Run with regular python.exe, not pythonw.exe,
so you can see the verification output.
"""
import os
import subprocess

import win32com.client

from common import ROOT, ConfigError, load_config, pythonw


def main():
    try:
        cfg = load_config()
    except ConfigError as e:
        raise SystemExit("CONFIG ERROR: %s" % e)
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
        print("saved", path)
        print("  target:", v.TargetPath)
        print("  args:  ", v.Arguments)
        print("  icon:  ", v.IconLocation)


if __name__ == "__main__":
    main()
