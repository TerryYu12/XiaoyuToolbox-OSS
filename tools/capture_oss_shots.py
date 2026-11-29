# -*- coding: utf-8 -*-
"""一键抓取 XiaoyuToolbox-OSS 纯净开源版全功能高清截图（脱敏 + 隔离 + 隐私打码）。"""
import copy
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OSS_DIR = os.path.join(os.path.dirname(ROOT), "XiaoyuToolbox-OSS")
sys.path.insert(0, OSS_DIR)

import stats_server
import codex_switcher
import antigravity_switcher
import clash_inspector

ALL_MODULES = [
    'ai-briefing', 'ai-news', 'ai-rankings', 'ai-compare',
    'agent-codex', 'agent-antigravity', 'games', 'cleaner',
    'nodes', 'translate', 'clipboard'
]

class CleanCaptureHandler(stats_server.Handler):
    def do_GET(self):
        p = urllib.parse.urlparse(self.path).path

        if p == '/api/appearance':
            cfg = stats_server.load_appearance_config()
            cfg.setdefault('modules', {})['installed'] = ALL_MODULES
            return self._json(cfg)

        if p == '/api/codex/status':
            raw = codex_switcher.get_codex_status()
            data = copy.deepcopy(raw)
            if data.get('current_active'):
                data['current_active']['email'] = 'developer@example.com'
                data['current_active']['account_id'] = '31c7de90-8888-4444-9999-123456789abc'
            demo_names = ['Dev Plus', 'Team Pro', 'Work Account']
            demo_emails = ['developer@example.com', 'team-collab@example.com', 'work-pro@example.com']
            for i, prof in enumerate(data.get('profiles', [])):
                prof['name'] = demo_names[i % len(demo_names)]
                if prof.get('info'):
                    prof['info']['email'] = demo_emails[i % len(demo_emails)]
                    prof['info']['account_id'] = f'31c7de90-8888-4444-9999-00000000000{i+1}'
            return self._json(data)

        if p == '/api/antigravity/status':
            raw = antigravity_switcher.get_antigravity_status()
            data = copy.deepcopy(raw)
            if data.get('current_active'):
                data['current_active']['email'] = 'developer@gmail.com'
            demo_names = ['主力工位', '备用开发', '团队研发']
            demo_emails = ['developer@gmail.com', 'dev.research@gmail.com', 'workspace.team@gmail.com']
            for i, prof in enumerate(data.get('profiles', [])):
                prof['name'] = demo_names[i % len(demo_names)]
                prof['email'] = demo_emails[i % len(demo_emails)]
                if prof.get('info'):
                    prof['info']['email'] = demo_emails[i % len(demo_emails)]
            return self._json(data)

        if p == '/api/clash/inspector/current':
            res = clash_inspector.probe_current_ip()
            data = copy.deepcopy(res)
            # RFC 5737 测试文档安全 IP
            if data.get('proxy_egress'):
                pe = data['proxy_egress']
                pe['ip'] = '198.51.100.88'
                pe['asn'] = 'AS13335'
                pe['org'] = 'Cloudflare, Inc.'
                pe['city'] = 'Tokyo'
                pe['country'] = 'Japan'
            if data.get('direct_egress'):
                de = data['direct_egress']
                de['ip'] = '203.0.113.12'
                de['asn'] = 'AS4134'
                de['org'] = 'China Telecom'
                de['city'] = 'Shanghai'
                de['country'] = 'China'
            return self._json(data)

        return super().do_GET()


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


def redact_all_screenshots(out_dir):
    """精确遮蔽敏感数据（IP、ISP、归属地、账号名、邮箱、城市）。"""
    # 1. clash_nodes.png
    p_nodes = os.path.join(out_dir, 'clash_nodes.png')
    if os.path.exists(p_nodes):
        im = Image.open(p_nodes)
        boxes = [
            # 左卡（代理出口）
            (235, 282, 420, 318),  # 代理出口 IP
            (235, 325, 360, 348),  # 代理城市/国家副标题
            (375, 360, 685, 380),  # ASN 行
            (565, 383, 685, 403),  # AS 域名行
            (430, 406, 685, 426),  # IP 范围行
            (320, 488, 685, 665),  # 详细多源归属地清单（Cloudflare, DB-IP, Ping0 全覆盖）

            # 右卡（本地真实宽带）
            (735, 282, 920, 318),  # 真实宽带出口 IP
            (735, 325, 960, 348),  # 宽带城市/国家副标题
            (880, 360, 1190, 380), # 宽带 ASN 行
            (1070, 383, 1190, 403),# 宽带 AS 域名行
            (935, 406, 1190, 426), # 宽带 IP 范围行
            (825, 488, 1190, 665), # 宽带详细多源归属地清单
        ]
        for b in boxes:
            apply_mosaic(im, b, block_size=8)
        im.save(p_nodes)
        print(f"[redact] clash_nodes.png: {len(boxes)} 处敏感网络信息完成打码", flush=True)

    # 2. codex_switcher.png
    p_codex = os.path.join(out_dir, 'codex_switcher.png')
    if os.path.exists(p_codex):
        im = Image.open(p_codex)
        boxes = [
            (300, 222, 475, 242),  # 当前邮箱值
            (315, 246, 560, 265),  # Account ID 值
            (635, 208, 955, 255),  # 预设 1 名称与完整邮箱
            (635, 268, 955, 315),  # 预设 2 名称与完整邮箱
        ]
        for b in boxes:
            apply_mosaic(im, b, block_size=6)
        im.save(p_codex)
        print(f"[redact] codex_switcher.png: {len(boxes)} 处账号信息完成打码", flush=True)

    # 3. antigravity_switcher.png
    p_anti = os.path.join(out_dir, 'antigravity_switcher.png')
    if os.path.exists(p_anti):
        im = Image.open(p_anti)
        boxes = [
            (300, 222, 470, 242),  # 当前邮箱值
            (635, 208, 955, 255),  # 预设 1 名称与完整邮箱
            (635, 268, 955, 315),  # 预设 2 名称与完整邮箱
            (635, 328, 955, 375),  # 预设 3 名称与完整邮箱
        ]
        for b in boxes:
            apply_mosaic(im, b, block_size=6)
        im.save(p_anti)
        print(f"[redact] antigravity_switcher.png: {len(boxes)} 处账号信息完成打码", flush=True)

    # 4. dashboard.png
    p_dash = os.path.join(out_dir, 'dashboard.png')
    if os.path.exists(p_dash):
        im = Image.open(p_dash)
        apply_mosaic(im, (505, 647, 565, 673), block_size=6)  # 天气城市
        im.save(p_dash)
        print("[redact] dashboard.png: 1 处地理城市位置完成打码", flush=True)


def main():
    srv = stats_server.ThreadingHTTPServer(('127.0.0.1', 18790), CleanCaptureHandler)
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    print('[capture] OSS 干净服务已在 18790 启动', flush=True)
    time.sleep(1)

    out_dir = os.path.join(ROOT, 'assets', 'screenshots')
    os.makedirs(out_dir, exist_ok=True)
    chrome = r"C:\Program Files\Google\Chrome\Application\chrome.exe"

    shots = [
        ('dashboard', 'dashboard.png', 3000),
        ('translate', 'translate.png', 3000),
        ('nodes', 'clash_nodes.png', 4000),
        ('cleaner', 'diskcleaner.png', 3000),
        ('agent/codex', 'codex_switcher.png', 3000),
        ('agent/antigravity', 'antigravity_switcher.png', 3000),
        ('rankings', 'ai_rankings.png', 3000),
        ('games', 'epic_games.png', 3000),
        ('clipboard', 'clipboard.png', 3000),
    ]

    for route, fname, budget in shots:
        target = os.path.join(out_dir, fname)
        url = f"http://127.0.0.1:18790/#/{route}"
        cmd = [
            chrome, '--headless=new', '--disable-gpu', '--hide-scrollbars',
            '--window-size=1280,850', f'--virtual-time-budget={budget}',
            f'--screenshot={target}', url
        ]
        subprocess.run(cmd)
        ok = os.path.exists(target)
        sz = os.path.getsize(target) if ok else 0
        print(f'[capture] {route} -> {fname}: {ok} ({sz} bytes)', flush=True)

    srv.shutdown()
    print('[capture] 全部截图初采完成，开始执行安全脱敏打码流水线...', flush=True)
    redact_all_screenshots(out_dir)
    print('[capture] 全部截图安全打码处理完成！', flush=True)


if __name__ == '__main__':
    main()
