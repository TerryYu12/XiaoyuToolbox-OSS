# -*- coding: utf-8 -*-
"""对 XiaoyuToolbox-OSS 截图中的隐私与网络敏感信息进行专业马赛克打码（脱敏）。"""
import os
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCREENSHOTS_DIR = os.path.join(ROOT, 'assets', 'screenshots')

def apply_mosaic(im, box, block_size=8):
    """在指定矩形区域内应用像素级马赛克。"""
    x1, y1, x2, y2 = box
    crop = im.crop(box)
    w, h = crop.size
    if w <= 0 or h <= 0:
        return
    small = crop.resize((max(1, w // block_size), max(1, h // block_size)), Image.Resampling.BILINEAR)
    mosaic = small.resize((w, h), Image.Resampling.NEAREST)
    im.paste(mosaic, box)

def redact_clash_nodes():
    path = os.path.join(SCREENSHOTS_DIR, 'clash_nodes.png')
    if not os.path.exists(path):
        return
    im = Image.open(path)
    boxes = [
        # 左卡（代理出站）
        (235, 282, 420, 318),  # 代理出口 IP
        (235, 325, 360, 348),  # 出口城市/国家副标题
        (375, 360, 685, 380),  # ASN 行
        (565, 383, 685, 403),  # AS 域名行
        (430, 406, 685, 426),  # IP 范围行
        (320, 488, 685, 665),  # 详细多源归属地清单（Cloudflare, DB-IP, Ping0 全覆盖）

        # 右卡（本地真实宽带）
        (735, 282, 920, 318),  # 真实宽带出口 IP
        (735, 325, 960, 348),  # 宽带城市/国家副标题
        (880, 360, 1190, 380), # ASN 行
        (1070, 383, 1190, 403),# AS 域名行
        (935, 406, 1190, 426), # IP 范围行
        (825, 488, 1190, 665), # 宽带详细多源归属地清单
    ]
    for b in boxes:
        apply_mosaic(im, b, block_size=8)
    im.save(path)
    print(f"[redact] clash_nodes.png 打码完成（{len(boxes)} 处敏感区域遮蔽）")

def redact_codex_switcher():
    path = os.path.join(SCREENSHOTS_DIR, 'codex_switcher.png')
    if not os.path.exists(path):
        return
    im = Image.open(path)
    boxes = [
        # 左侧当前活跃账号卡片
        (300, 222, 475, 242),  # 当前邮箱值
        (315, 246, 560, 265),  # Account ID 值

        # 右侧预设列表
        (635, 208, 955, 255),  # 预设账号 1（名称与邮箱）
        (635, 268, 955, 315),  # 预设账号 2（名称与邮箱）
    ]
    for b in boxes:
        apply_mosaic(im, b, block_size=6)
    im.save(path)
    print(f"[redact] codex_switcher.png 打码完成（{len(boxes)} 处账号敏感信息遮蔽）")

def redact_antigravity_switcher():
    path = os.path.join(SCREENSHOTS_DIR, 'antigravity_switcher.png')
    if not os.path.exists(path):
        return
    im = Image.open(path)
    boxes = [
        # 左侧当前活跃账号卡片
        (300, 222, 470, 242),  # 当前邮箱值

        # 右侧预设列表
        (635, 208, 955, 255),  # 预设账号 1（名称与邮箱）
        (635, 268, 955, 315),  # 预设账号 2（名称与邮箱）
        (635, 328, 955, 375),  # 预设账号 3（名称与邮箱）
    ]
    for b in boxes:
        apply_mosaic(im, b, block_size=6)
    im.save(path)
    print(f"[redact] antigravity_switcher.png 打码完成（{len(boxes)} 处账号敏感信息遮蔽）")

def redact_dashboard():
    path = os.path.join(SCREENSHOTS_DIR, 'dashboard.png')
    if not os.path.exists(path):
        return
    im = Image.open(path)
    boxes = [
        (505, 647, 565, 673),  # 天气卡片中的地理城市名称
    ]
    for b in boxes:
        apply_mosaic(im, b, block_size=6)
    im.save(path)
    print(f"[redact] dashboard.png 打码完成（{len(boxes)} 处地理位置遮蔽）")

def main():
    redact_clash_nodes()
    redact_codex_switcher()
    redact_antigravity_switcher()
    redact_dashboard()

if __name__ == '__main__':
    main()
