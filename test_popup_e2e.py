# -*- coding: utf-8 -*-
"""弹窗端到端验证 v9：存 A/B 两图 + 局部差分定位弹窗矩形 + 双文本回读。"""
import sys
import time

sys.path.insert(0, r"F:\AI Flies\hermes work\工具\划词翻译")

from PIL import ImageChops, ImageGrab

from popup import TransPopup
from selection import load_config
from translate_backend import HOST, PORT

TMP = r"C:\Users\11\AppData\Local\Temp"
cfg = load_config()
p = TransPopup(cfg, host=HOST, port=PORT)
time.sleep(1.5)
p.hide()
time.sleep(1.2)
A = ImageGrab.grab()
A.save(TMP + r"\popup_A.png")

p.show("The old man sat by the window, watching the rain blur "
       "the streetlights into halos of amber.", "zh")
time.sleep(3.0)
wp = p.win_pos
B = ImageGrab.grab()
B.save(TMP + r"\popup_B.png")
print("mapped:", p.mapped, "| win_pos:", wp, "| B:", B.size)

# 局部差分（以 Tk 坐标 1.25 倍为中心）
cx, cy, cw, ch = wp
cx2, cy2 = int(cx * 1.25), int(cy * 1.25)
reg = (max(cx2 - 250, 0), max(cy2 - 250, 0),
       min(cx2 + int(cw * 1.25) + 250, B.width),
       min(cy2 + int(ch * 1.25) + 250, B.height))
print("region:", reg)
ca = A.crop(reg).convert("RGB")
cb = B.crop(reg).convert("RGB")
d = ImageChops.difference(ca, cb).convert("L")
m = d.point(lambda v: 255 if v > 25 else 0)
bb = m.getbbox()
print("local diff bbox:", bb)
if bb:
    l, t, r, b = bb
    print("local diff size:", r - l, "x", b - t)
    gx, gy = reg[0] + l, reg[1] + t
    crop = B.crop((max(gx - 16, 0), max(gy - 16, 0),
                   min(reg[0] + r + 16, B.width),
                   min(reg[1] + b + 16, B.height)))
    crop.save(TMP + r"\popup_crop9.png")
    print("crop:", crop.size)
    from ocr import ocr_image
    tt, e = ocr_image(crop, lang="auto", upscale=3)
    print("OCR(crop):", repr(tt[:300]))
    src_mark = "old man" in tt.lower() or "wi" in tt.lower()
    cn = [x for x in ("老人", "窗", "雨", "琥珀", "光晕", "凝视", "街灯") if x in tt]
    print("source-preview found:", src_mark, "| zh markers:", cn)
print("TEST-DONE")
