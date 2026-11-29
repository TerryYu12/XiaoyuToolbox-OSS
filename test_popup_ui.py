# -*- coding: utf-8 -*-
"""弹窗 UI 重构验证（2026-09-28）：假流式驱动全场景，截图留档。

覆盖：短文自适应、长文限高、原文展开/收起、置顶、复制、失败重试提示、
toast 模式、长原文短译文、方向自动判断。全部走真实队列与 UI 线程，
后端打桩离线可跑。截图用实时几何（完成态），不用打开时刻的 win_pos。
"""
import sys
import time

sys.path.insert(0, r"F:\AI Flies\hermes work\hermes-tools\划词翻译")

from PIL import ImageGrab

import translate_backend as tb
from popup import TransPopup
from selection import load_config
from tray_app import _auto_direction

TMP = r"C:\Users\11\AppData\Local\Temp"
results = {}


def fake_stream_good(text, to="zh", engine=None, **kw):
    """把入参原文回显成「测试译文」前缀的分块流，模拟流式翻译。"""
    out = f"【测试译文·{to}】{text[::-1]}"
    step = max(len(out) // 6, 1)
    for i in range(0, len(out), step):
        yield out[i:i + step]
        time.sleep(0.12)


def fake_stream_fail(text, to="zh", engine=None, **kw):
    raise RuntimeError("接口超时(测试模拟)")


LONG_ZH = ("本段用于验证长文本的自适应高度与滚轮区域。" * 18)[:380]
LONG_SRC = ("这是一段很长的原文，用来验证原文区默认只显示两行并带展开尾巴。" * 6)[:200]


def live_geo():
    """UI 线程回读当前窗口几何，返回 (x, y, w, h)。"""
    box = {}

    def _cap():
        w = p._win
        box["g"] = (w.winfo_x(), w.winfo_y(),
                    w.winfo_width(), w.winfo_height())
    p._q.put(("call", _cap))
    time.sleep(0.4)
    return box.get("g")


def shot(name, pad=40):
    g = live_geo()
    if not g:
        print(f"[{name}] 无几何信息！")
        return
    x, y, w, h = g
    d = 1.25  # 系统 DPI 缩放（Tk 逻辑坐标 → 物理像素）
    box = (max(int(x * d) - pad, 0), max(int(y * d) - pad, 0),
           int((x + w) * d) + pad, int((y + h) * d) + pad)
    img = ImageGrab.grab(box)
    path = f"{TMP}\\popup_{name}.png"
    img.save(path)
    print(f"[{name}] geo={g} -> {path}")
    results[f"{name}_geo"] = g


cfg = load_config()
p = TransPopup(cfg)

# ---- 1. 短文本（自适应应得出矮窗口）
tb.translate_stream_unified = fake_stream_good
time.sleep(1.2)
p.show("Hello world.", "zh")
time.sleep(2.8)
shot("short")
p._q.put(("call", lambda: results.update(hint_after_done=p._hint.cget("text"))))

# ---- 2. 长文本（限高内加高）
p.show(LONG_ZH, "zh")
time.sleep(3.4)
shot("long")

# ---- 3. 原文展开（默认 2 行 -> 展开加高），再收起
p.show(LONG_SRC, "zh")
time.sleep(3.0)
shot("srccollapsed")
p._q.put(("call", lambda: p._toggle_src()))          # 展开
time.sleep(0.8)
shot("srcexpanded")
p._q.put(("call", lambda: p._toggle_src()))          # 收起
time.sleep(0.8)
shot("srccollapsed2")

# ---- 4. 置顶：提示应变为置顶文案
p._q.put(("call", lambda: p._toggle_pin()))
time.sleep(0.5)
p._q.put(("call", lambda: results.update(
    pin_hint=p._hint.cget("text"), pin_color=p._hint.cget("fg"))))
p._q.put(("call", lambda: p._toggle_pin()))          # 取消置顶还原

# ---- 5. 失败路径：提示条显示失败并可重试（重试要在 toast 之前验，
#         toast 会开新窗清掉失败态）
tb.translate_stream_unified = fake_stream_fail
p.show("trigger fail", "zh")
time.sleep(2.2)
shot("fail")
p._q.put(("call", lambda: results.update(
    fail_hint=p._hint.cget("text"), failed=bool(p._failed))))
tb.translate_stream_unified = fake_stream_good
p._q.put(("call", lambda: p._retry()))
time.sleep(3.0)
results["retry_body"] = p._body_text.strip()[:40]
shot("retry")

# ---- 6. 复制：win32clipboard 直读校验（打掉提示条的 Tk 调用）
p._set_hint = lambda *a, **k: None
p._copy_body()
del p._set_hint          # 恢复实例方法
time.sleep(0.3)
try:
    import win32clipboard as w
    import win32con
    w.OpenClipboard()
    got = w.GetClipboardData(win32con.CF_UNICODETEXT)
    w.CloseClipboard()
    results["copy_ok"] = got == p._body_text.strip()
    results["copied_text_marked"] = p._copied_text == p._body_text.strip()
except Exception as e:
    results["copy_ok"] = f"ERR {e}"

# ---- 7. toast 模式
p._toast("测试通知：后台任务完成")
time.sleep(1.4)
shot("toast")

# ---- 8. 方向自动判断
results["dir_en"] = _auto_direction("你好世界こんにちは안녕하세요")
results["dir_zh"] = _auto_direction("The quick brown fox jumps.")

for k, v in results.items():
    print(f"RESULT {k} = {v}")
print("TEST-DONE")
