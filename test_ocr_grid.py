# -*- coding: utf-8 -*-
"""决定性 GRID 测试：全屏 3x3 大字母网格，拖中心格，看 OCR 读回哪个格子。

- 本进程先导入 PIL.ImageGrab（会让本进程变为 per-monitor aware，坐标=物理）
- 网格词：ALPHA BRAVO CHARLIE / DELTA ECHO FOXTROT / GOLF HOTEL INDIA
- 拖 中心格(ECHO) -> 期望 OCR 含 "ECHO"
  若含左上角词 -> 截屏区域偏左上（坐标换算 bug）
用法：python test_grid.py <tray_pid1> [pid2 ...]
"""
import ctypes
import ctypes.wintypes as wt
import sys
import time

from PIL import ImageGrab  # 先导入：本进程变 per-monitor aware

import tkinter as tk

kernel32 = ctypes.windll.kernel32
user32 = ctypes.windll.user32
shcore = ctypes.windll.shcore
shcore.GetProcessDpiAwareness.restype = ctypes.c_long
shcore.GetProcessDpiAwareness.argtypes = [ctypes.c_void_p,
                                          ctypes.POINTER(ctypes.c_int)]
user32.PostThreadMessageW.restype = wt.BOOL
user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]

AWARE = {0: "UNAWARE", 1: "SYSTEM_AWARE", 2: "PER_MONITOR"}


def aware(tag):
    v = ctypes.c_int(-1)
    shcore.GetProcessDpiAwareness(kernel32.GetCurrentProcess(),
                                  ctypes.byref(v))
    try:
        dpi = user32.GetDpiForSystem()
    except Exception:
        dpi = -1
    print(f"[{tag}] awareness={AWARE.get(v.value, v.value)} "
          f"dpi={dpi} metrics={user32.GetSystemMetrics(0)}x"
          f"{user32.GetSystemMetrics(1)}")


aware("start (after ImageGrab import)")

VK_CTRL, VK_MENU, VK_S, VK_ESC = 0x11, 0x12, 0x53, 0x1B
KEYUP = 0x0002
MD, MU = 0x0002, 0x0004
WM_HOTKEY, HK_OCR = 0x0312, 9003

WORDS = ["ALPHA", "BRAVO", "CHARLIE", "DELTA", "ECHO", "FOXTROT",
         "GOLF", "HOTEL", "INDIA"]

pids = set(int(a) for a in sys.argv[1:])

# ---- 全屏 3x3 网格 ----
root = tk.Tk()
root.overrideredirect(True)
root.attributes("-topmost", True)
root.configure(bg="white")
sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
print(f"tk screen={sw}x{sh}")
root.geometry(f"{sw}x{sh}+0+0")
cw, ch = sw // 3, sh // 3
for r in range(3):
    for c in range(3):
        lb = tk.Label(root, text=WORDS[r * 3 + c], bg="white", fg="black",
                      font=("Arial", 44, "bold"))
        lb.place(x=c * cw, y=r * ch, width=cw, height=ch)
root.update()
time.sleep(0.8)
print(f"grid up, cells {cw}x{ch}")

# ---- 触发热键 ----
user32.keybd_event(VK_CTRL, 0, 0, 0)
user32.keybd_event(VK_MENU, 0, 0, 0)
time.sleep(0.05)
user32.keybd_event(VK_S, 0, 0, 0)
time.sleep(0.05)
user32.keybd_event(VK_S, 0, KEYUP, 0)
user32.keybd_event(VK_MENU, 0, KEYUP, 0)
user32.keybd_event(VK_CTRL, 0, KEYUP, 0)
print("hotkey sent; waiting overlay")
time.sleep(2.0)

# 检查框选层
def tray_overlay():
    res = []

    def cb(hwnd, lparam):
        wp = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wp))
        if wp.value in pids:
            cls = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls, 256)
            rc = wt.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rc))
            if "Tk" in cls.value and user32.IsWindowVisible(hwnd):
                res.append((hwnd, (rc.left, rc.top, rc.right, rc.bottom)))
        return True

    user32.EnumWindows(ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)(cb),
                       0)
    return res


ov = tray_overlay()
print("overlay windows:", ov)
if not ov:
    print("!! 框选层没出来")
    root.destroy()
    raise SystemExit(1)

img0 = ImageGrab.grab()
img0.save(r"C:\Users\11\AppData\Local\Temp\grid_before_drag.png")

# ---- 拖中心格（物理坐标，本进程 aware）----
x1, y1 = cw + 100, ch + 60
x2, y2 = 2 * cw - 100, 2 * ch - 60
user32.SetCursorPos(x1, y1)
time.sleep(0.3)
user32.mouse_event(MD, 0, 0, 0, 0)
time.sleep(0.15)
for i in range(1, 9):
    user32.SetCursorPos(x1 + (x2 - x1) * i // 8, y1 + (y2 - y1) * i // 8)
    time.sleep(0.06)
user32.mouse_event(MU, 0, 0, 0, 0)
print(f"drag: ({x1},{y1}) -> ({x2},{y2})  [中心格应为 ECHO]")

time.sleep(0.8)
ImageGrab.grab().save(r"C:\Users\11\AppData\Local\Temp\grid_after_drag.png")
time.sleep(5.0)

user32.keybd_event(VK_ESC, 0, 0, 0)
time.sleep(0.05)
user32.keybd_event(VK_ESC, 0, KEYUP, 0)
time.sleep(0.4)
root.destroy()
print("TEST-DONE")
