# -*- coding: utf-8 -*-
"""一期本地翻译模型管理自测：GGUF 解析、多模板适配、外部探测与 HTTP 接口全链。"""
import json
import os
import struct
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import local_model_manager as lmm
import translate_backend as tb
import stats_server
import module_runtime as mr


def _pack_gguf_str(s: str) -> bytes:
    b = s.encode("utf-8")
    return struct.pack("<Q", len(b)) + b


def make_gguf_v3(path: Path, arch="qwen35", name="TestModel", file_type=15,
                 chat_template="{{ messages }}", extra_tokens=120):
    """构造带 scalar / string / string-array 的合法 GGUF v3 文件头。"""
    kvs = [
        ("general.architecture", 8, _pack_gguf_str(arch)),
        ("general.name", 8, _pack_gguf_str(name)),
        ("general.file_type", 4, struct.pack("<I", file_type)),
    ]
    # 插入大 string array 模拟 tokenizer.ggml.tokens，验证数组快速跳过逻辑
    arr_body = bytearray()
    arr_body += struct.pack("<I", 8)  # elem_type = STRING
    arr_body += struct.pack("<Q", extra_tokens)
    for i in range(extra_tokens):
        arr_body += _pack_gguf_str(f"tok_{i}")
    kvs.append(("tokenizer.ggml.tokens", 9, bytes(arr_body)))
    if chat_template is not None:
        kvs.append(("tokenizer.chat_template", 8, _pack_gguf_str(chat_template)))

    buf = bytearray()
    buf += b"GGUF"
    buf += struct.pack("<I", 3)            # version = 3
    buf += struct.pack("<Q", 0)            # tensor_count = 0
    buf += struct.pack("<Q", len(kvs))     # kv_count
    for k, vtype, vbytes in kvs:
        buf += _pack_gguf_str(k)
        buf += struct.pack("<I", vtype)
        buf += vbytes
    path.write_bytes(bytes(buf))


def _http_req(url: str, method="GET", body=None, timeout=5):
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with op.open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8", "replace"))


class TestGGUFAndProfiles(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="xy_lmm_test_"))
        with lmm._GGUF_CACHE_LOCK:
            lmm._GGUF_CACHE.clear()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_synthetic_gguf_v3_and_invalid_magic(self):
        good = self.tmp / "Demo-Qwen3.5-4B-Q4_K_M.gguf"
        make_gguf_v3(
            good,
            arch="qwen35",
            name="Demo-Qwen3.5-4B",
            file_type=15,
            chat_template="{% if enable_thinking %}<think>{% endif %}",
            extra_tokens=300,
        )
        meta = lmm.read_gguf_metadata(good)
        self.assertTrue(meta["valid_gguf"])
        self.assertEqual(meta["version"], 3)
        self.assertEqual(meta["architecture"], "qwen35")
        self.assertEqual(meta["name"], "Demo-Qwen3.5-4B")
        self.assertEqual(meta["file_type"], "Q4_K_M")
        self.assertTrue(meta["has_think_template"])

        bad = self.tmp / "broken.gguf"
        bad.write_bytes(b"NOT_A_GGUF_FILE")
        bad_meta = lmm.read_gguf_metadata(bad)
        self.assertFalse(bad_meta["valid_gguf"])
        self.assertIn("error", bad_meta)

    def test_real_hermes_gguf_if_present(self):
        real = Path(os.environ.get("LOCALAPPDATA", "")) / "hermes" / "models" / "Qwen3.5-4B-Q4_K_M.gguf"
        if not real.is_file():
            self.skipTest("本机未预置 Hermes Qwen3.5-4B-Q4_K_M.gguf")
        with lmm._GGUF_CACHE_LOCK:
            lmm._GGUF_CACHE.clear()
        t0 = time.perf_counter()
        meta = lmm.read_gguf_metadata(real)
        ms = (time.perf_counter() - t0) * 1000
        self.assertTrue(meta["valid_gguf"])
        self.assertEqual(meta["architecture"], "qwen35")
        self.assertTrue(meta["has_think_template"])
        self.assertLess(ms, 200.0, f"GGUF 解析耗时过慢: {ms:.1f}ms")

    def test_profiles_and_payloads(self):
        self.assertEqual(lmm.infer_prompt_profile("HY-MT1.5-1.8B-Q4_K_M.gguf"), "hy_mt")
        self.assertEqual(lmm.infer_prompt_profile("translategemma-4b-it-Q4_K_M.gguf"), "translategemma")
        self.assertEqual(lmm.infer_prompt_profile("Qwen3.5-4B-Q4_K_M.gguf"), "qwen_think")
        self.assertEqual(lmm.infer_prompt_profile("llama-3.1-8b.gguf"), "generic_chat")

        self.assertEqual(
            lmm.llama_server_extra_args("qwen_think"),
            ["--jinja", "-rea", "off", "--reasoning-format", "auto"],
        )
        self.assertEqual(lmm.llama_server_extra_args("hy_mt"), ["--jinja"])

        p_qwen = lmm.build_translation_payload("qwen_think", "Hello", to="zh")
        self.assertEqual(p_qwen["chat_template_kwargs"], {"enable_thinking": False})
        self.assertEqual(p_qwen["messages"][0]["role"], "system")

        p_hymt = lmm.build_translation_payload("hy_mt", "Hello", to="zh", model="hy-mt1.5:1.8b")
        self.assertEqual(len(p_hymt["messages"]), 1)
        self.assertEqual(p_hymt["messages"][0]["role"], "user")
        self.assertIn("将以下文本翻译为中文", p_hymt["messages"][0]["content"])
        self.assertEqual(p_hymt["model"], "hy-mt1.5:1.8b")

        p_gemma_struct = lmm.build_translation_payload("translategemma", "Hello", to="zh", structured_gemma=True)
        content = p_gemma_struct["messages"][0]["content"]
        self.assertIsInstance(content, list)
        self.assertEqual(content[0]["source_lang_code"], "en")
        self.assertEqual(content[0]["target_lang_code"], "zh")
        self.assertEqual(content[0]["text"], "Hello")

        p_gemma_plain = lmm.build_translation_payload("translategemma", "你好", to="en", structured_gemma=False)
        self.assertIsInstance(p_gemma_plain["messages"][0]["content"], str)
        self.assertIn("Chinese (zh) to English (en)", p_gemma_plain["messages"][0]["content"])

    def test_scan_and_resolve_priority(self):
        managed_dir = self.tmp / "managed"
        hermes_dir = self.tmp / "hermes"
        custom_dir = self.tmp / "extra"
        for d in (managed_dir, hermes_dir, custom_dir):
            d.mkdir(parents=True, exist_ok=True)

        f1 = managed_dir / "HY-MT1.5-1.8B-Q4_K_M.gguf"
        f2 = hermes_dir / "HY-MT1.5-1.8B-Q4_K_M.gguf"  # 同名不同目录
        f3 = hermes_dir / "Qwen3.5-4B-Q4_K_M.gguf"
        f4 = custom_dir / "translategemma-4b-it-Q4_K_M.gguf"
        make_gguf_v3(f1, arch="hunyuan", name="HY-MT1.5-1.8B", chat_template=None)
        make_gguf_v3(f2, arch="hunyuan", name="HY-MT1.5-1.8B", chat_template=None)
        make_gguf_v3(f3, arch="qwen35", name="Qwen3.5-4B")
        make_gguf_v3(f4, arch="gemma3", name="translategemma-4b-it", chat_template=None)

        orig_legacy = lmm.legacy_model_dirs
        orig_def = lmm.default_models_dir
        try:
            lmm.legacy_model_dirs = lambda: [hermes_dir]
            lmm.default_models_dir = lambda: managed_dir
            scanned = lmm.scan_local_models(
                models_dir=str(managed_dir),
                custom_models=[str(f1), str(f4)],  # f1 重复应去重并保留 managed 来源
            )
            by_path = {x["path"]: x for x in scanned}
            self.assertEqual(by_path[str(f1)]["source"], "managed")
            self.assertEqual(by_path[str(f4)]["source"], "custom")
            self.assertEqual(by_path[str(f4)]["inferred_profile"], "translategemma")

            # 按文件名解析应优先命中 managed 目录
            resolved = lmm.resolve_model_path("HY-MT1.5-1.8B-Q4_K_M.gguf", models_dir=str(managed_dir), custom_models=[str(f4)])
            self.assertEqual(resolved, f1)
            # 按自定义文件命中
            resolved4 = lmm.resolve_model_path(str(f4), models_dir=str(managed_dir), custom_models=[str(f4)])
            self.assertEqual(resolved4, f4)
        finally:
            lmm.legacy_model_dirs = orig_legacy
            lmm.default_models_dir = orig_def


class TestMockProvidersAndStatsServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.records = {"ollama_payloads": [], "lms_payloads": [], "gemma_attempts": []}

        class MockOllamaHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == "/api/tags":
                    body = json.dumps({"models": [{"name": "hy-mt1.5:1.8b", "size": 1150000000}]}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(n).decode("utf-8"))
                cls.records["ollama_payloads"].append(payload)
                if payload.get("stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    for chunk in ("你好，", "流式混元！"):
                        line = f'data: {json.dumps({"choices": [{"delta": {"content": chunk}}]})}\n\n'.encode("utf-8")
                        self.wfile.write(line)
                    self.wfile.write(b"data: [DONE]\n\n")
                else:
                    body = json.dumps({"choices": [{"message": {"content": "你好，混元！"}}]}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

        class MockLMSHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == "/v1/models":
                    body = json.dumps({"data": [{"id": "translategemma-4b-it"}]}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(n).decode("utf-8"))
                cls.records["lms_payloads"].append(payload)
                body = json.dumps({"choices": [{"message": {"content": "Hello, Gemma!"}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        class MockLlamaGemmaHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(n).decode("utf-8"))
                cls.records["gemma_attempts"].append(payload)
                first_content = payload["messages"][0]["content"]
                # 模拟新版 llama.cpp 对严格结构化 content 拒收 400，迫使客户端降级纯文本重试
                if isinstance(first_content, list):
                    err = json.dumps({"error": "template expects string"}).encode()
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(err)))
                    self.end_headers()
                    self.wfile.write(err)
                    return
                body = json.dumps({"choices": [{"message": {"content": "降级成功译文"}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        cls.ol_srv = ThreadingHTTPServer(("127.0.0.1", 0), MockOllamaHandler)
        cls.lms_srv = ThreadingHTTPServer(("127.0.0.1", 0), MockLMSHandler)
        cls.gemma_srv = ThreadingHTTPServer(("127.0.0.1", 0), MockLlamaGemmaHandler)
        cls.stats_srv = ThreadingHTTPServer(("127.0.0.1", 0), stats_server.Handler)

        for srv in (cls.ol_srv, cls.lms_srv, cls.gemma_srv, cls.stats_srv):
            threading.Thread(target=srv.serve_forever, daemon=True).start()

        cls.ol_url = f"http://127.0.0.1:{cls.ol_srv.server_address[1]}"
        cls.lms_url = f"http://127.0.0.1:{cls.lms_srv.server_address[1]}"
        cls.gemma_port = cls.gemma_srv.server_address[1]
        cls.stats_url = f"http://127.0.0.1:{cls.stats_srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        for srv in (cls.ol_srv, cls.lms_srv, cls.gemma_srv, cls.stats_srv):
            srv.shutdown()
            srv.server_close()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="xy_srv_test_"))
        self._orig_cfg = tb.CONFIG_FILE
        self._orig_app = mr._appearance_path
        tb.CONFIG_FILE = self.tmp / "config.json"
        app_file = self.tmp / "appearance.json"
        app_file.write_text(json.dumps({"modules": {"installed": ["translate", "dashboard", "status"]}}), encoding="utf-8")
        mr._appearance_path = lambda: str(app_file)
        with mr._cache_lock:
            mr._cache_sig = None
            mr._cache_ids = None
        with stats_server._EXT_PROBE_LOCK:
            stats_server._EXT_PROBE_CACHE.update({"ts": 0.0, "key": None, "data": None})
        self.records["ollama_payloads"].clear()
        self.records["lms_payloads"].clear()
        self.records["gemma_attempts"].clear()

    def tearDown(self):
        import shutil
        tb.CONFIG_FILE = self._orig_cfg
        mr._appearance_path = self._orig_app
        with mr._cache_lock:
            mr._cache_sig = None
            mr._cache_ids = None
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_probe_and_translate_external_services(self):
        probed = lmm.probe_external_services(ollama_url=self.ol_url, lmstudio_url=self.lms_url, timeout=2.0)
        self.assertTrue(probed["ollama"]["available"])
        self.assertEqual(probed["ollama"]["models"][0]["name"], "hy-mt1.5:1.8b")
        self.assertTrue(probed["lmstudio"]["available"])
        self.assertEqual(probed["lmstudio"]["models"][0]["name"], "translategemma-4b-it")

        # 切到 Ollama（HY-MT 模板）验证非流式与流式翻译
        tb.save_trans_engine_config({
            "trans_engine": "local",
            "local_provider": "ollama",
            "local_ollama_url": self.ol_url,
            "local_ollama_model": "hy-mt1.5:1.8b",
            "local_model_profile": "auto",
        })
        ready, err = tb.is_local_ready()
        self.assertTrue(ready, err)
        out = tb.translate_unified("Hello world", to="zh", engine="local")
        self.assertEqual(out, "你好，混元！")
        stream_out = "".join(tb.translate_stream_unified("Hello world", to="zh", engine="local"))
        self.assertEqual(stream_out, "你好，流式混元！")
        self.assertEqual(len(self.records["ollama_payloads"]), 2)
        self.assertEqual(self.records["ollama_payloads"][0]["model"], "hy-mt1.5:1.8b")
        self.assertEqual(len(self.records["ollama_payloads"][0]["messages"]), 1)

        # 切到 LM Studio（TranslateGemma 模板）
        tb.save_trans_engine_config({
            "local_provider": "lmstudio",
            "local_lmstudio_url": self.lms_url,
            "local_lmstudio_model": "translategemma-4b-it",
        })
        out_lms = tb.translate_unified("你好", to="en", engine="local")
        self.assertEqual(out_lms, "Hello, Gemma!")
        self.assertIsInstance(self.records["lms_payloads"][0]["messages"][0]["content"], str)

    def test_translategemma_structured_fallback_retry(self):
        tb.save_trans_engine_config({
            "trans_engine": "local",
            "local_provider": "managed",
            "local_model": "translategemma-4b-it-Q4_K_M.gguf",
            "local_model_profile": "translategemma",
        })
        out = tb.translate("Hello", to="zh", host="127.0.0.1", port=self.gemma_port)
        self.assertEqual(out, "降级成功译文")
        self.assertEqual(len(self.records["gemma_attempts"]), 2)
        self.assertIsInstance(self.records["gemma_attempts"][0]["messages"][0]["content"], list)
        self.assertIsInstance(self.records["gemma_attempts"][1]["messages"][0]["content"], str)

    def test_stats_server_local_endpoints(self):
        # 1) 初始状态：managed 且 8899 未运行 -> /api/translate local 应 503
        code, st = _http_req(f"{self.stats_url}/api/translate/local/status")
        self.assertEqual(code, 200)
        self.assertTrue(st["ok"])
        self.assertEqual(len(st["recommended"]), 4)
        self.assertGreaterEqual(len(st["profiles"]), 5)

        if not tb.port_busy():
            code_tr, err_tr = _http_req(
                f"{self.stats_url}/api/translate",
                method="POST",
                body={"text": "Hello", "to": "zh", "engine": "local"},
            )
            self.assertEqual(code_tr, 503)
            self.assertIn("error", err_tr)

        # 2) 导入自定义 GGUF 模型（坏文件拒收 400；合法文件添加并激活）
        bad_file = self.tmp / "fake.gguf"
        bad_file.write_bytes(b"BAD")
        c_bad, r_bad = _http_req(
            f"{self.stats_url}/api/translate/local/select",
            method="POST",
            body={"add_custom_model": str(bad_file)},
        )
        self.assertEqual(c_bad, 400)
        self.assertFalse(r_bad["ok"])

        good_file = self.tmp / "HY-MT1.5-1.8B-Q4_K_M.gguf"
        make_gguf_v3(good_file, arch="hunyuan", name="HY-MT1.5-1.8B", chat_template=None)
        c_ok, r_ok = _http_req(
            f"{self.stats_url}/api/translate/local/select",
            method="POST",
            body={"add_custom_model": str(good_file), "trans_engine": "local"},
        )
        self.assertEqual(c_ok, 200)
        self.assertTrue(r_ok["ok"])
        self.assertEqual(r_ok["status"]["effective_profile"], "hy_mt")
        self.assertTrue(any(m["path"] == str(good_file) for m in r_ok["status"]["local_models"]))

        # 移除自选模型
        c_rm, r_rm = _http_req(
            f"{self.stats_url}/api/translate/local/select",
            method="POST",
            body={"remove_custom_model": str(good_file)},
        )
        self.assertEqual(c_rm, 200)
        self.assertNotIn(str(good_file), r_rm["status"]["config"]["local_custom_models"])

        # 3) 切到 mock Ollama -> /api/translate local 200 成功返回译文
        c_ol, r_ol = _http_req(
            f"{self.stats_url}/api/translate/local/select",
            method="POST",
            body={
                "local_provider": "ollama",
                "local_ollama_url": self.ol_url,
                "local_ollama_model": "hy-mt1.5:1.8b",
                "trans_engine": "local",
            },
        )
        self.assertEqual(c_ol, 200)
        self.assertTrue(r_ol["status"]["running"])
        self.assertEqual(r_ol["status"]["active_display"], "Ollama · hy-mt1.5:1.8b")

        c_t, r_t = _http_req(
            f"{self.stats_url}/api/translate",
            method="POST",
            body={"text": "Hello", "to": "zh", "engine": "local"},
        )
        self.assertEqual(c_t, 200)
        self.assertEqual(r_t["translation"], "你好，混元！")

        # 4) /api/toolbox/status 应同步动态模型名与 provider
        c_tb, r_tb = _http_req(f"{self.stats_url}/api/toolbox/status")
        self.assertEqual(c_tb, 200)
        self.assertEqual(r_tb["translate"]["provider"], "ollama")
        self.assertEqual(r_tb["translate"]["model"], "Ollama · hy-mt1.5:1.8b")
        self.assertTrue(r_tb["translate"]["running"])


class TestPhase2HardwareDownloaderAndDelete(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import io
        import zipfile

        cls.tmp_root = Path(tempfile.mkdtemp(prefix="xy_p2_srv_"))
        gguf_src = cls.tmp_root / "payload.gguf"
        make_gguf_v3(gguf_src, arch="hunyuan", name="HY-MT1.5-1.8B", chat_template=None, extra_tokens=400)
        # 补足到 ~200KB 以便分段 Range 测试
        cls.gguf_bytes = gguf_src.read_bytes() + (b"\x00" * 180000)

        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("llama-b99999/llama-server.exe", b"MZ_FAKE_LLAMA_SERVER")
            zf.writestr("llama-b99999/ggml-vulkan.dll", b"MZ_FAKE_VULKAN")
        cls.zip_bytes = zbuf.getvalue()
        cls.seen_ranges = []

        class MockDownloadHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == "/fail":
                    self.send_response(500)
                    self.end_headers()
                    return
                if self.path == "/bad":
                    data = b"NOT_GGUF_CORRUPT"
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if self.path == "/runtime.zip":
                    data = cls.zip_bytes
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if self.path == "/model.gguf":
                    data = cls.gguf_bytes
                    rng = self.headers.get("Range")
                    cls.seen_ranges.append(rng)
                    if rng and rng.startswith("bytes="):
                        start = int(rng.split("=", 1)[1].split("-", 1)[0])
                        if start >= len(data):
                            self.send_response(416)
                            self.send_header("Content-Range", f"bytes */{len(data)}")
                            self.end_headers()
                            return
                        chunk = data[start:]
                        self.send_response(206)
                        self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
                        self.send_header("Content-Length", str(len(chunk)))
                        self.end_headers()
                        self.wfile.write(chunk)
                        return
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                self.send_response(404)
                self.end_headers()

        cls.dl_srv = ThreadingHTTPServer(("127.0.0.1", 0), MockDownloadHandler)
        cls.stats_srv = ThreadingHTTPServer(("127.0.0.1", 0), stats_server.Handler)
        for s in (cls.dl_srv, cls.stats_srv):
            threading.Thread(target=s.serve_forever, daemon=True).start()
        cls.dl_url = f"http://127.0.0.1:{cls.dl_srv.server_address[1]}"
        cls.stats_url = f"http://127.0.0.1:{cls.stats_srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        import shutil
        for s in (cls.dl_srv, cls.stats_srv):
            s.shutdown()
            s.server_close()
        shutil.rmtree(cls.tmp_root, ignore_errors=True)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="xy_p2_case_"))
        self.managed_dir = self.tmp / "models"
        self.runtime_dir = self.tmp / "runtime"
        self.hermes_dir = self.tmp / "hermes"
        for d in (self.managed_dir, self.runtime_dir, self.hermes_dir):
            d.mkdir(parents=True, exist_ok=True)

        self._orig_cfg = tb.CONFIG_FILE
        self._orig_app = mr._appearance_path
        self._orig_def_models = lmm.default_models_dir
        self._orig_def_rt = lmm.default_runtime_dir
        self._orig_rec = [dict(x) for x in lmm.RECOMMENDED_MODELS]

        tb.CONFIG_FILE = self.tmp / "config.json"
        app_file = self.tmp / "appearance.json"
        app_file.write_text(json.dumps({"modules": {"installed": ["translate", "dashboard", "status"]}}), encoding="utf-8")
        mr._appearance_path = lambda: str(app_file)
        with mr._cache_lock:
            mr._cache_sig = None
            mr._cache_ids = None

        lmm.default_models_dir = lambda: self.managed_dir
        lmm.default_runtime_dir = lambda: self.runtime_dir
        self.seen_ranges.clear()
        with lmm.download_manager._lock:
            lmm.download_manager._tasks.clear()
            lmm.download_manager._cancels.clear()
            lmm.download_manager._threads.clear()
            lmm.download_manager._part_paths.clear()

    def tearDown(self):
        import shutil
        tb.CONFIG_FILE = self._orig_cfg
        mr._appearance_path = self._orig_app
        lmm.default_models_dir = self._orig_def_models
        lmm.default_runtime_dir = self._orig_def_rt
        lmm.RECOMMENDED_MODELS[:] = self._orig_rec
        with mr._cache_lock:
            mr._cache_sig = None
            mr._cache_ids = None
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_detect_hardware_and_fit(self):
        hw = lmm.detect_hardware()
        self.assertIn("ram_gb", hw)
        self.assertIn("cpu_cores", hw)
        self.assertIn("recommended_backend", hw)
        self.assertIn(hw["recommended_backend"], ("vulkan", "cpu"))

        rec_2g = {"vram_gb": 2, "size_gb": 1.13}
        rec_8g = {"vram_gb": 8, "size_gb": 4.62}
        hw_8g = {"vendor": "nvidia", "vram_gb": 8.0, "ram_gb": 16.0}
        hw_cpu = {"vendor": "none", "vram_gb": 0.0, "ram_gb": 16.0}
        self.assertEqual(lmm.evaluate_model_fit(rec_2g, hw_8g), "recommended")
        self.assertEqual(lmm.evaluate_model_fit(rec_8g, hw_8g), "recommended")
        self.assertEqual(lmm.evaluate_model_fit(rec_2g, hw_cpu), "ok")
        self.assertEqual(lmm.evaluate_model_fit(rec_8g, hw_cpu), "tight")

    def test_resumable_download_failover_and_bad_gguf(self):
        dest = self.managed_dir / "HY-MT1.5-1.8B-Q4_K_M.gguf"
        part = dest.with_name(dest.name + ".part")
        half = len(self.gguf_bytes) // 2
        part.write_bytes(self.gguf_bytes[:half])

        cancel_evt = threading.Event()
        events = []
        # 镜像 1 返回 500 -> 自动接力到镜像 2 并带 Range: bytes=<half>- 续传 206
        got = lmm._download_file_resumable(
            [("Mirror1", f"{self.dl_url}/fail"), ("Mirror2", f"{self.dl_url}/model.gguf")],
            dest,
            cancel_evt,
            lambda dl, tot, spd, mir: events.append((dl, tot, mir)),
            expected_size=len(self.gguf_bytes),
            chunk_size=16384,
        )
        self.assertEqual(got, part)
        self.assertEqual(part.read_bytes(), self.gguf_bytes)
        self.assertTrue(any(r == f"bytes={half}-" for r in self.seen_ranges))
        self.assertTrue(lmm.read_gguf_metadata(part)["valid_gguf"])
        part.unlink()

        # 坏魔数文件通过 DownloadManager 下载应被 GGUF 校验拦截并清理 .part
        lmm.RECOMMENDED_MODELS[0]["download_mirrors"] = [("Bad", f"{self.dl_url}/bad")]
        lmm.RECOMMENDED_MODELS[0]["size_bytes"] = 16
        lmm.download_manager.start_model_download("hy-mt1.5-1.8b", models_dir=str(self.managed_dir))
        for _ in range(60):
            snap = lmm.download_manager.snapshot().get("model:hy-mt1.5-1.8b") or {}
            if snap.get("state") in ("error", "completed"):
                break
            time.sleep(0.05)
        self.assertEqual(snap.get("state"), "error")
        self.assertFalse(dest.exists())
        self.assertFalse(part.exists())

    def test_runtime_zip_install_and_delete_guard(self):
        def fake_resolver(bk):
            return "b99999", [("llama-b99999-bin-win-vulkan-x64.zip", f"{self.dl_url}/runtime.zip", len(self.zip_bytes))]

        lmm.download_manager.start_runtime_install(backend="vulkan", release_resolver=fake_resolver)
        snap = {}
        for _ in range(80):
            snap = lmm.download_manager.snapshot().get("runtime:vulkan") or {}
            if snap.get("state") in ("completed", "error"):
                break
            time.sleep(0.05)
        self.assertEqual(snap.get("state"), "completed", snap)
        exe = self.runtime_dir / "b99999-vulkan" / "llama-server.exe"
        self.assertTrue(exe.is_file())
        self.assertEqual(snap.get("dest_path"), str(exe))

        # 安全删除守卫：托管目录外不可删，托管目录内可删
        outside = self.hermes_dir / "keep.gguf"
        outside.write_bytes(self.gguf_bytes)
        with self.assertRaises(ValueError):
            lmm.delete_managed_model(str(outside), models_dir=str(self.managed_dir))
        self.assertTrue(outside.is_file())

        inside = self.managed_dir / "del_me.gguf"
        inside.write_bytes(self.gguf_bytes)
        res = lmm.delete_managed_model(str(inside), models_dir=str(self.managed_dir))
        self.assertTrue(res["ok"])
        self.assertFalse(inside.is_file())

    def test_phase2_stats_server_endpoints(self):
        # 1) status 含 hardware / downloads
        c, st = _http_req(f"{self.stats_url}/api/translate/local/status")
        self.assertEqual(c, 200)
        self.assertIn("hardware", st)
        self.assertIn("downloads", st)
        self.assertIn("fit", st["recommended"][0])

        # 2) 配置托管目录并模拟下载推荐模型 -> 验证落正与删除
        _http_req(
            f"{self.stats_url}/api/translate/local/select",
            method="POST",
            body={"local_models_dir": str(self.managed_dir)},
        )
        lmm.RECOMMENDED_MODELS[0]["download_mirrors"] = [("LocalMock", f"{self.dl_url}/model.gguf")]
        lmm.RECOMMENDED_MODELS[0]["size_bytes"] = len(self.gguf_bytes)
        c_dl, r_dl = _http_req(
            f"{self.stats_url}/api/translate/local/model/download",
            method="POST",
            body={"model_id": "hy-mt1.5-1.8b"},
        )
        self.assertEqual(c_dl, 200)
        self.assertTrue(r_dl["ok"])

        dest = self.managed_dir / "HY-MT1.5-1.8B-Q4_K_M.gguf"
        for _ in range(80):
            _, st2 = _http_req(f"{self.stats_url}/api/translate/local/status")
            rec0 = next(x for x in st2["recommended"] if x["id"] == "hy-mt1.5-1.8b")
            if rec0["installed"] and (rec0.get("download_task") or {}).get("state") == "completed":
                break
            time.sleep(0.05)
        self.assertTrue(dest.is_file())

        # 删除刚下载的托管模型
        c_del, r_del = _http_req(
            f"{self.stats_url}/api/translate/local/model/delete",
            method="POST",
            body={"path": str(dest)},
        )
        self.assertEqual(c_del, 200)
        self.assertTrue(r_del["ok"])
        self.assertFalse(dest.is_file())

        # 越界删除拒收 400
        outside = self.hermes_dir / "out.gguf"
        outside.write_bytes(b"GGUF")
        c_oob, r_oob = _http_req(
            f"{self.stats_url}/api/translate/local/model/delete",
            method="POST",
            body={"path": str(outside)},
        )
        self.assertEqual(c_oob, 400)
        self.assertFalse(r_oob["ok"])

        # 非法运行时后端拒收 400
        c_rt, r_rt = _http_req(
            f"{self.stats_url}/api/translate/local/runtime/install",
            method="POST",
            body={"backend": "invalid"},
        )
        self.assertEqual(c_rt, 400)
        self.assertFalse(r_rt["ok"])

        # 取消清理 .part 接口可用
        part = dest.with_name(dest.name + ".part")
        part.write_bytes(b"1234")
        c_can, r_can = _http_req(
            f"{self.stats_url}/api/translate/local/download/cancel",
            method="POST",
            body={"task_id": "model:hy-mt1.5-1.8b", "discard": True},
        )
        self.assertEqual(c_can, 200)
        self.assertFalse(part.exists())


if __name__ == "__main__":
    unittest.main()
