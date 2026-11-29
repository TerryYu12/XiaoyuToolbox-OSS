# -*- coding: utf-8 -*-
"""epic_claimer 自测：页面判定词表 / 免费判定与时间窗 / 缓存与尝试限次 / 模块路由与调度联动。

运行：python test_epic_claimer.py
不触碰 8790 端口与 Epic 真实接口：GraphQL 解析用样例 JSON 打桩；
缓存指向临时目录；领取窗口 opener 替换为记录器。
"""
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import epic_claimer as ec
import module_runtime as mr

PASS = []
FAIL = []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    mark = "[OK]" if cond else "[FAIL]"
    print(f"  {mark} {name} {detail}")


def test_judge_page():
    print("== 页面判定（judge_page）==")
    cases = [
        # (说明, probe dict, 期望 kind, 期望点击文本或 None)
        ("中文详情页主按钮", {"url": "https://store.epicgames.com/zh-CN/p/foo",
                              "body": "Foo 游戏 立即领取", "btns": ["立即领取", "分享"]},
         "get", "立即领取"),
        ("英文详情页 Get 按钮", {"url": "https://store.epicgames.com/en-US/p/foo",
                                 "body": "Foo Get", "btns": ["Get", "Refund Type"]},
         "get", "Get"),
        ("中文真页「获取」主按钮（2026-10-10 实测词）",
         {"url": "https://store.epicgames.com/zh-CN/p/foo",
          "body": "Foo 获取 愿望清单 分享", "btns": ["获取", "愿望清单", "分享"]},
         "get", "获取"),
        ("已拥有优先：「获取」+ 在库中 不点",
         {"url": "https://store.epicgames.com/zh-CN/p/foo",
          "body": "在库中 获取", "btns": ["获取"]},
         "owned", None),
        ("已拥有（中文）", {"url": "https://store.epicgames.com/zh-CN/p/foo",
                            "body": "在库中", "btns": ["获取", "已拥有"]},
         "owned", None),
        ("已拥有（英文 Get Started 不能点）", {"url": "https://store.epicgames.com/en-US/p/foo",
                                               "body": "In Library", "btns": ["Get Started"]},
         "owned", None),
        ("0 元订单确认弹层", {"url": "https://store.epicgames.com/zh-CN/p/foo",
                              "body": "确定下订单", "btns": ["下订单", "取消"]},
         "checkout", "下订单"),
        ("英文下单弹层", {"url": "https://store.epicgames.com/en-US/p/foo",
                          "body": "Place Order", "btns": ["Place Order", "Cancel"]},
         "checkout", "Place Order"),
        ("订单协议按钮优先于下订单", {"url": "https://store.epicgames.com/zh-CN/p/foo",
                                   "body": "下订单", "btns": ["我同意", "下订单"]},
         "checkout", "我同意"),
        ("背景有获取但弹层有下订单时优先下订单",
         {"url": "https://store.epicgames.com/zh-CN/p/foo",
          "body": "下订单", "btns": ["获取", "下订单"]},
         "checkout", "下订单"),
        ("年龄门禁提示页自动点继续",
         {"url": "https://store.epicgames.com/zh-CN/p/foo",
          "body": "本产品包含适合成熟受众的内容 18+", "btns": ["继续", "返回"]},
         "age_gate", "继续"),
        ("安全验证码（hCaptcha/Arkose）前台感知",
         {"url": "https://store.epicgames.com/zh-CN/p/foo",
          "body": "foo", "btns": ["获取"], "hasCaptcha": True},
         "captcha", None),
        ("Cookie 弹窗拦截",
         {"url": "https://store.epicgames.com/zh-CN/p/foo",
          "body": "我们使用 cookie", "btns": ["接受所有 Cookie", "获取"]},
         "cookie", "接受所有 Cookie"),
        ("登录页跳转 URL", {"url": "https://store.epicgames.com/login?productName=foo",
                            "body": "登录", "btns": ["登录"]},
         "login", None),
        ("谢谢页", {"url": "https://store.epicgames.com/zh-CN/p/foo",
                    "body": "谢谢您的购买", "btns": []},
         "done", None),
        (" SPA 未渲染完", {"url": "https://store.epicgames.com/zh-CN/p/foo",
                           "body": "加载中", "btns": []},
         "unknown", None),
    ]
    for name, probe, kind, click in cases:
        got_kind, got_click = ec.judge_page(json.dumps(probe))
        check(name, got_kind == kind and got_click == click,
              f"got ({got_kind}, {got_click})")
    # 无效输入不抛异常
    check("坏 JSON 返回 unknown", ec.judge_page("not-json")[0] == "unknown")


def test_parse_and_window():
    print("== GraphQL 元素解析与时间窗 ==")
    now = __import__("datetime").datetime(2026, 10, 10, 12, 0, tzinfo=__import__("datetime").timezone.utc)
    ok_offer = {"startDate": "2026-10-08T15:00:00.000Z", "endDate": "2026-10-15T15:00:00.000Z",
                "discountSetting": {"discountPercentage": 0}}
    not_free = dict(ok_offer, discountSetting={"discountPercentage": 20})
    future = {"startDate": "2026-12-10T17:00:00.000Z", "endDate": "2027-01-07T23:59:00.000Z",
              "discountSetting": {"discountPercentage": 0}}
    expired = {"startDate": "2026-09-01T15:00:00.000Z", "endDate": "2026-09-08T15:00:00.000Z",
               "discountSetting": {"discountPercentage": 0}}
    check("免费 + 在窗内", ec._is_free_promo(ok_offer) and ec._within_window(ok_offer, now))
    check("折扣 20% 不算免费", not ec._is_free_promo(not_free))
    check("未开抢不算当前", not ec._within_window(future, now))
    check("已过期不算当前", not ec._within_window(expired, now))

    el = {
        "id": "abc123", "title": "测试游戏",
        "catalogNs": {"mappings": [{"pageSlug": "test-game-x", "pageType": "productHome"}]},
        "keyImages": [{"type": "OfferImageWide", "url": "https://cdn/img.jpg"}],
        "promotions": {"promotionalOffers": [{"promotionalOffers": [ok_offer]}],
                       "upcomingPromotionalOffers": []},
    }
    item = ec._parse_element(el)
    check("pageSlug 取自 catalogNs", item and item["slug"] == "test-game-x", str(item and item["slug"]))
    check("图片取 OfferImageWide", item and item["image"] == "https://cdn/img.jpg")
    el_nosl = dict(el, catalogNs={"mappings": []}, productSlug="with-home/home")
    check("回退 productSlug 去掉 /home", ec._parse_element(el_nosl)["slug"] == "with-home")
    check("无 slug 条目丢弃", ec._parse_element({"id": "x", "title": "y"}) is None)


def test_cache_and_attempts(tmp):
    print("== 缓存 / 尝试限次 / 领取回调 ==")
    ec._cache_path = lambda: str(tmp / "epic_claimer_cache.json")
    ec._save_cache({"current": [{"id": "o1", "title": "游戏一", "slug": "g1",
                                 "image": "", "url": "https://store/p/g1"}],
                    "upcoming": [], "auto": True, "claims": {},
                    "attempts": {}})
    state = ec.get_state()
    check("未领取状态 unclaimed", state["current"][0]["status"] == "unclaimed")
    check("自动领取默认开", state["auto"] is True)

    # 记录器 opener：模拟窗口逐个 claimed / failed
    seen = {}

    def fake_opener(items, on_done):
        seen["items"] = items
        seen["on_done"] = on_done
        return True

    ec.set_claim_window_opener(fake_opener)
    ret = ec.start_claim(source="manual")
    check("手动一键领取窗口已启动", ret.get("ok") and ret.get("started"), str(ret))
    check("待领列表含游戏一", [x["id"] for x in seen["items"]] == ["o1"])
    seen["on_done"](["claimed"])
    state = ec.get_state()
    check("领取后状态 claimed", state["current"][0]["status"] == "claimed")
    check("历史已记录", len(state["history"]) == 1)

    # 尝试限次：未领取 + 当日已试 3 次 → attempted，自动调度 start_claim(source='auto') 拒绝
    today = time.strftime("%Y-%m-%d")
    ec._save_cache({"current": [{"id": "o2", "title": "游戏二", "slug": "g2",
                                 "image": "", "url": "https://store/p/g2"}],
                    "upcoming": [], "auto": True, "claims": {},
                    "attempts": {f"{today}|o2": ec.CLAIM_ATTEMPT_LIMIT}})
    state = ec.get_state()
    check("达限后状态 attempted", state["current"][0]["status"] == "attempted")
    ret_auto = ec.start_claim(source="auto")
    check("达限后自动调度拒绝", not ret_auto.get("started") and "上限" in (ret_auto.get("reason") or ""),
          str(ret_auto))
    # 手动一键领取不被尝试限次阻拦，且会自动重置尝试锁定
    ret_manual = ec.start_claim(source="manual")
    check("手动一键领取不受当日上限阻拦", ret_manual.get("started"), str(ret_manual))
    seen["on_done"](["claimed"])
    # 手动指定 offerIds 也可强行领取
    ret = ec.start_claim(offer_ids=["o2"], source="manual")
    check("手动指定单卡可强行领取", ret.get("started"))
    seen["on_done"](["claimed"])


def test_module_route():
    print("== 模块路由与安装表 ==")
    check("/api/games/* 归属 games", mr.route_module("/api/games/epic/refresh") == "games")
    check("games 模块名注册", mr.MODULE_NAMES.get("games") == "Epic喜加一")
    check("games 可删数据清单", any("epic_claimer_cache" in p for p, _, _ in mr.data_files("games")))
    check("games 非核心可卸载", "games" not in mr.CORE_MODULES)


def main():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        test_judge_page()
        test_parse_and_window()
        test_cache_and_attempts(tmp)
        test_module_route()
    print(f"\n通过 {len(PASS)} 项 / 失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项:", FAIL)
        sys.exit(1)


if __name__ == "__main__":
    main()
