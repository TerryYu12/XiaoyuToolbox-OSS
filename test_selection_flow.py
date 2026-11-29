# -*- coding: utf-8 -*-
"""最终取词验证：模拟点击激活测试窗 -> 直接取词 + 集成热键流程。

会短暂跳一下你的鼠标光标（点在测试窗上），结束会还原，别慌。
用法：python final_selection_test.py <tray_pid1> [pid2 ...]
"""
import ctypes
import ctypes.wintypes as wt
import sys
import time
import tkinter as tk

sys.path.insert(0, r"F:\AI Flies\hermes work\工具\划词翻译")

import win32clipboard as w
import win32con

kernel32 = ctypes.windll.kernel32
user32 = ctypes.windll.user32

user32.GetForegroundWindow.restype = wt.HWND
user32.WindowFromPoint.restype = wt.HWND
user32.WindowFromPoint.argtypes = [wt.POINT]
user32.GetAncestor.restype = wt.HWND
user32.GetAncestor.argtypes = [wt.HWND, ctypes.c_uint]
user32.PostThreadMessageW.restype = wt.BOOL
user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]

GA_ROOT = 2
WM_HOTKEY = 0x0312
HK_ZH = 9001
VK_CTRL, VK_SHIFT = 0x11, 0x10
KEYUP = 0x0002
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004

TH32CS_SNAPTHREAD = 4


class THREADENTRY32(ctypes.Structure):
    _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD),
                ("th32ThreadID", wt.DWORD), ("th32OwnerProcessID", wt.DWORD),
                ("tpBasePri", ctypes.c_long), ("tpDeltaPri", ctypes.c_long),
                ("dwFlags", wt.DWORD)]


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


def set_clip(t):
    try:
        w.OpenClipboard()
        w.EmptyClipboard()
        w.SetClipboardData(win32con.CF_UNICODETEXT, t)
        w.CloseClipboard()
    except Exception as e:
        print("set_clip fail:", e)


pids = set(int(a) for a in sys.argv[1:])
TEST_TEXT = "The old man sat by the window."

root = tk.Tk()
root.geometry("360x120+300+300")
root.attributes("-topmost", True)      # 必须置顶：否则被前台窗口盖住
txt = tk.Text(root, width=42, height=3, font=("Consolas", 12))
txt.pack(padx=10, pady=10)
txt.insert("1.0", TEST_TEXT)
txt.tag_add("sel", "1.0", "end")
root.update()
hwnd = int(root.winfo_id())
print("test window hwnd:", hwnd)

# --- 模拟点击激活（点标题栏区域，避开 Text 以免清选择）---
old = wt.POINT()
user32.GetCursorPos(ctypes.byref(old))

rect = wt.RECT()
user32.GetWindowRect(hwnd, ctypes.byref(rect))
cx = (rect.left + rect.right) // 2
cy = rect.top + 12                      # 标题栏
# Tk 普通窗口有 wrapper（外层包装）：winfo_id 是内层，命中测试会撞外层。
# 判定必须比较"窗口树的根"而不是句柄本身。
troot = user32.GetAncestor(hwnd, GA_ROOT)


def over_mine():
    at = user32.WindowFromPoint(wt.POINT(cx, cy))
    ar = user32.GetAncestor(at, GA_ROOT)
    return at, ar, (at == troot or ar == troot or at == hwnd)


user32.SetCursorPos(cx, cy)
time.sleep(0.15)
at, ar, match = over_mine()
print(f"pt=({cx},{cy}) at={at} at_root={ar} target={hwnd} target_root={troot} match={match}")

if not match:
    cx2, cy2 = int(cx * 1.25), int(cy * 1.25)
    user32.SetCursorPos(cx2, cy2)
    time.sleep(0.15)
    cx, cy = cx2, cy2
    at, ar, match = over_mine()
    print(f"pt=({cx},{cy}) at={at} at_root={ar} match={match}")

if not match:
    print("!! 守卫拦截：坐标下不是测试窗树，放弃点击")
    user32.SetCursorPos(old.x, old.y)
    root.destroy()
    raise SystemExit(1)

user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
time.sleep(0.05)
user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
time.sleep(0.4)
fg = user32.GetForegroundWindow()
print("foreground after click:", fg, "match:", fg == hwnd)

# 重新确保选中（保险）
txt.tag_add("sel", "1.0", "end")
root.update()

# --- A) 直接调用取词函数 ---
set_clip("ZZZ-marker-different")
from selection import get_selected_text, load_config
cfg = load_config()
res = get_selected_text(cfg)
print("A) direct get_selected_text:", repr(res))

# --- B) 集成流程：按住 Ctrl+Shift -> 投递热键 -> 松开 ---
set_clip("ZZZ-marker-different-2")
txt.tag_add("sel", "1.0", "end")
root.update()
user32.keybd_event(VK_CTRL, 0, 0, 0)
user32.keybd_event(VK_SHIFT, 0, 0, 0)
for pid, tid in threads_of(pids):
    user32.PostThreadMessageW(tid, WM_HOTKEY, HK_ZH, 0)
time.sleep(0.25)
user32.keybd_event(VK_SHIFT, 0, KEYUP, 0)
user32.keybd_event(VK_CTRL, 0, KEYUP, 0)
print("B) hotkey posted with modifiers held, released after 250ms")

time.sleep(4.0)
user32.SetCursorPos(old.x, old.y)       # 还原光标
root.destroy()
print("TEST-DONE")
