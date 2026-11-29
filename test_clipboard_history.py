# -*- coding: utf-8 -*-
"""clipboard_history 模块自测：去重 / MRU / 上限 / 截断 / 落盘回读 / 真实剪贴板集成。

运行：python test_clipboard_history.py
不触碰 8790 端口；真实剪贴板测试后会恢复原内容。
"""
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import clipboard_history as ch

PASS = []
FAIL = []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(f"  {'✓' if cond else '✗ FAIL'} {name} {detail}")


def main():
    from clipboard_utils import copy_text_to_clipboard as win_copy
    # ---- 沙盒：STORE 指到临时目录，不动真实缓存 ----
    tmp = Path(tempfile.mkdtemp(prefix="clip_test_"))
    ch.STORE = tmp / "clipboard_cache.json"
    ch._items.clear()
    ch._next_id = 1
    ch._enabled = True

    print("== 基础逻辑 ==")
    ok = ch.add_item("alpha")
    check("新增条目", ok and len(ch._items) == 1)
    ok = ch.add_item("alpha")
    check("与最近一条相同 -> 跳过", not ok and len(ch._items) == 1)
    ch.add_item("beta")
    ch.add_item("gamma")
    check("顺序为最新在前",
          [it["text"] for it in ch._items] == ["gamma", "beta", "alpha"])
    ch.add_item("alpha")
    check("与更早条目重复 -> MRU 置顶",
          [it["text"] for it in ch._items] == ["alpha", "gamma", "beta"])
    check("MRU 后 id 不变", ch._items[0]["id"] == 1)

    print("== 截断 ==")
    big = "x" * 25000
    ch.add_item(big)
    check("单条截断到 MAX_CHARS",
          ch._items[0]["chars"] == ch.MAX_CHARS and ch._items[0]["truncated"])
    check("截断内容长度正确", len(ch._items[0]["text"]) == ch.MAX_CHARS)

    print("== 上限 ==")
    ch._items.clear()
    ch._next_id = 1
    for i in range(ch.MAX_ITEMS + 5):
        ch.add_item(f"item-{i:03d}")
    check(f"上限 {ch.MAX_ITEMS} 条", len(ch._items) == ch.MAX_ITEMS)
    check("最旧被挤出", ch._items[0]["text"] == f"item-{ch.MAX_ITEMS + 4:03d}"
          and ch._items[-1]["text"] == f"item-005")

    print("== 落盘回读 ==")
    ch._save()
    snap = json.loads(ch.STORE.read_text(encoding="utf-8"))
    check("落盘含 enabled", snap["enabled"] is True)
    ch._items.clear()
    ch._enabled = False
    ch._load()
    check("回读条数一致", len(ch._items) == ch.MAX_ITEMS)
    check("回读顺序一致", ch._items[0]["text"] == f"item-{ch.MAX_ITEMS + 4:03d}")
    check("enabled 回读", ch._enabled is True)
    check("_next_id 续接", ch._next_id == ch.MAX_ITEMS + 6)
    nid = ch._next_id
    ch.add_item("after-reload")
    check("回读后新 id 不冲突", ch._items[0]["id"] == nid)

    print("== 开关 ==")
    ch.set_enabled(False)
    check("关闭监听", ch.get_state()["enabled"] is False)
    ch.set_enabled(True)

    print("== 删除驻留抑制 ==")
    ch._items.clear()
    ch._next_id = 1
    ch._skip_text = None
    ch.add_item("del-me")
    win_copy("del-me")                  # 模拟：被删内容仍在剪贴板
    it = ch._items[0]
    ch.delete_item(it["id"])
    check("删除生效", all(x["text"] != "del-me" for x in ch._items))
    got = ch._read_clipboard_text()
    if got == "del-me":                 # 仅当剪贴板确实驻留该内容时验证抑制
        ch.add_item(got)                # 监听循环会做同样的调用，这里直接验证
        check("驻留内容不再补录", ch._skip_text == "del-me"
              and all(x["text"] != "del-me" for x in ch._items))
        ch.add_item("next-content")     # 剪贴板换新内容后解除抑制
        check("新内容解除抑制", ch._skip_text is None)

    print("== 真实剪贴板集成 ==")
    orig = ch._read_clipboard_text()
    print(f"  (原剪贴板内容 {len(orig or '')} 字符，测试后恢复)")
    win_copy("clip-test-你好-abc")
    got = ch._read_clipboard_text()
    check("ctypes 读剪贴板", got == "clip-test-你好-abc")
    ch.add_item(got)
    check("集成记录成功", ch._items and ch._items[0]["text"] == "clip-test-你好-abc")

    # copy_item：先塞一条已知内容，再走 API 路径写回
    ch._items.clear()
    ch._next_id = 1
    ch.add_item("AAA")
    ch.add_item("BBB")
    ret = ch.copy_item(1)
    check("copy_item 写回并置顶", ret.get("ok")
          and ch._items[0]["id"] == 1
          and ch._read_clipboard_text() == "AAA")

    # 恢复原剪贴板
    if orig:
        win_copy(orig)
    elif got:
        win_copy("")

    shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项:", FAIL)
        sys.exit(1)


if __name__ == "__main__":
    main()
