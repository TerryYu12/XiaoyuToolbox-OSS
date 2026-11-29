# -*- coding: utf-8 -*-
"""托盘菜单分发回归测试（2026-09-22）。

守的是这个坑：`TrackPopupMenu` 带 `TPM_RETURNCMD` 时系统**不会**给选中项
补发 WM_COMMAND，选中结果只在函数返回值里。旧代码把返回值丢了，于是
_wnd_proc 里的 WM_COMMAND 分支永远收不到消息——右键菜单四项（本地翻译
模型状态 / 打开工作台 / 启停本地翻译模型 / 退出）全部变死键，表现为
“点退出没反应”。

这里把 TrackPopupMenu 打桩成“用户点了第 N 项”直接返回该项 ID，
验证 _show_menu 确实把返回值分发回了 WM_COMMAND 分支。

用法：python test_tray_menu_dispatch.py   （需要能显示托盘图标的桌面会话）
"""
import ctypes
import time

import tray_icon
from tray_icon import (IDM_DASH, IDM_EXIT, IDM_STATUS, IDM_TOGGLE, TrayIcon)

calls = []
tray = TrayIcon(on_double_click=lambda: calls.append("dblclick"),
                on_status=lambda: "running",
                on_dashboard=lambda: calls.append("dashboard"),
                on_toggle=lambda: calls.append("toggle"),
                on_exit=lambda: calls.append("exit"))
assert tray.start(), "托盘创建失败"
assert tray.hwnd, "无 hwnd"

real_track = tray_icon.user32.TrackPopupMenu
real_balloon = tray._show_status_balloon
try:
    for cid, expect in ((IDM_STATUS, "status-balloon"),
                        (IDM_DASH, "dashboard"),
                        (IDM_TOGGLE, "toggle"),
                        (IDM_EXIT, "exit")):
        calls.clear()
        # 气泡通知没有可观察的回调，包一层记录
        tray._show_status_balloon = lambda h: calls.append("status-balloon")
        tray_icon.user32.TrackPopupMenu = lambda *a, _c=cid, **k: _c
        tray_icon.user32.TrackPopupMenu.restype = ctypes.c_int
        tray._show_menu(tray.hwnd)
        tray._show_status_balloon = real_balloon
        got = calls[:]
        print(f"ID={cid:<5} -> {got!r}")
        assert got == [expect], f"ID={cid} 期望 {expect}，实得 {got}"
        if cid == IDM_EXIT:
            # _quit 会 DestroyWindow 掉托盘窗口，测试到此为止
            break
        time.sleep(0.2)

    # 点菜单外部取消：返回 0，不该触发任何回调
    calls.clear()
    tray_icon.user32.TrackPopupMenu = lambda *a, **k: 0
    tray._show_menu(tray.hwnd)
    print("取消路径 calls =", calls)
    assert calls == [], f"取消不该触发回调: {calls}"
finally:
    tray_icon.user32.TrackPopupMenu = real_track
    tray._show_status_balloon = real_balloon

print("PASS: 四个菜单项 + 取消路径")
