# -*- coding: utf-8 -*-
"""弹窗端到端验证 v4：映射检查 + 窗口截图 OCR 回读。"""
import ctypes
import ctypes.wintypes as wt
import sys
import time

sys.path.insert(0, r"F:\AI Flies\hermes work\工具\划词翻译")

from popup import TransPopup
from selection import load_config
from translate_backend import HOST, PORT
from ocr import capture_region, ocr_image

user32 = ctypes.windll.user32


class TestPopup(TransPopup):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.got = []
        self.hwnd_ = None

    def _build_window(self):
        super()._build_window()
        try:
            self.hwnd_ = int(self.root.winfo_id())
        except Exception as e:
            self.hwnd_ = f"ERR:{e}"

    def _append(self, piece):
        self.got.append(piece)
        super()._append(piece)


cfg = load_config()
p = TestPopup(cfg, host=HOST, port=PORT)
p.show("The old man sat by the window, watching the rain.", "zh")
time.sleep(3.5)

print("STREAMED:", repr("".join(p.got)))
print("mapped:", p.mapped)
print("hwnd_:", p.hwnd_)

if isinstance(p.hwnd_, int) and p.hwnd_:
    hwnd = p.hwnd_
    print("IsWindow:", bool(user32.IsWindow(hwnd)))
    rect = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    l, t, r, b = rect.left, rect.top, rect.right, rect.bottom
    w, h = r - l, b - t
    print(f"rect: {l},{t} size {w}x{h}")
    if w > 50 and h > 50:
        img = capture_region(l, t, w, h)
        img.save(r"C:\Users\11\AppData\Local\Temp\popup_cap4.png")
        t2, e = ocr_image(img, lang="auto", upscale=2)
        print("OCR:", repr(t2[:220]))
        hit = any(k in t2 for k in ("老人", "窗", "雨", "琥珀", "光晕", "凝视"))
        print("contains translation markers:", hit)
p.hide()
print("TEST-DONE")
