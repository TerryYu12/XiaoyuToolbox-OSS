# -*- coding: utf-8 -*-
"""向 tray_app 投递 WM_HOTKEY 后，枚举其窗口验证 UI 真的渲染了。

用法：python post_and_check.py <pid1> [pid2 ...]
"""
import ctypes
import ctypes.wintypes as wt
import sys
import time

kernel32 = ctypes.windll.kernel32
user32 = ctypes.windll.user32

TH32CS_SNAPTHREAD = 0x00000004
WM_HOTKEY = 0x0312
HK_ZH = 9001


class THREADENTRY32(ctypes.Structure):
    _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD),
                ("th32ThreadID", wt.DWORD), ("th32OwnerProcessID", wt.DWORD),
                ("tpBasePri", ctypes.c_long), ("tpDeltaPri", ctypes.c_long),
                ("dwFlags", wt.DWORD)]


user32.PostThreadMessageW.restype = wt.BOOL
user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]


def threads_of(pids):
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0)
    te = THREADENTRY32()
    te.dwSize = ctypes.sizeof(te)
    out = []
    if kernel32.Thread32First(snap, ctypes.byref(te)):
        while True:
            if te.th32OwnerProcessID in pids:
                out.append((te.th32OwnerProcessID, te.th32ThreadID))
            if not kernel32.Thread32Next(snap, ctypes.byref(te)):
                break
    kernel32.CloseHandle(snap)
    return out


def windows_of(pids):
    res = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)

    def cb(hwnd, lparam):
        wpid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
        if wpid.value in pids:
            cls = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls, 256)
            rect = wt.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            vis = bool(user32.IsWindowVisible(hwnd))
            res.append((hwnd, cls.value,
                        (rect.left, rect.top, rect.right, rect.bottom), vis))
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return res


def main():
    pids = set(int(a) for a in sys.argv[1:])
    if not pids:
        print("usage: post_and_check.py <pid...>")
        return
    for pid, tid in threads_of(pids):
        user32.PostThreadMessageW(tid, WM_HOTKEY, HK_ZH, 0)
    print("posted WM_HOTKEY (9001) to all threads")
    time.sleep(2.0)
    print("--- windows after post ---")
    for hwnd, cls, rect, vis in windows_of(pids):
        w, h = rect[2] - rect[0], rect[3] - rect[1]
        print(f"hwnd={hwnd} class={cls} size={w}x{h} visible={vis} rect={rect}")


if __name__ == "__main__":
    main()
