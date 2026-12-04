# -*- coding: utf-8 -*-
"""小宇工具箱 · antigravity_switcher 模块单元测试。"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

import antigravity_switcher


class TestAntigravitySwitcher(unittest.TestCase):

    def setUp(self):
        self.test_dir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.test_dir.name)
        self.mock_accounts_file = self.tmp_path / "antigravity_accounts.json"

        antigravity_switcher._AG_QUOTA_CACHE.clear()
        antigravity_switcher._AG_403_BREAKER.clear()
        antigravity_switcher._AG_DISK_CACHE_LOADED = False

        self.patchers = [
            patch.object(antigravity_switcher, "ANTIGRAVITY_ACCOUNTS_FILE", self.mock_accounts_file),
            patch.object(antigravity_switcher, "LEGACY_PROFILES_DIR", self.tmp_path / "legacy_profiles"),
            patch.object(antigravity_switcher, "read_raw_credential", return_value=None),
            patch.object(antigravity_switcher, "get_process_status", return_value={"isRunning": False, "count": 0}),
        ]
        for p in self.patchers:
            p.start()

    def tearDown(self):
        for p in self.patchers:
            p.stop()
        antigravity_switcher._AG_QUOTA_CACHE.clear()
        antigravity_switcher._AG_403_BREAKER.clear()
        antigravity_switcher._AG_DISK_CACHE_LOADED = False
        self.test_dir.cleanup()

    def test_parse_cred_info_valid(self):
        # 构造有效凭据对象
        cred = {
            "token": {
                "access_token": "mock_access_token",
                "token_type": "Bearer",
                "refresh_token": "1//mock_refresh_token",
                "expiry": "2030-01-01T00:00:00Z"
            },
            "auth_method": "consumer",
            "id_token_email": "test@gmail.com"
        }
        info = antigravity_switcher.parse_cred_info(cred)
        self.assertEqual(info["email"], "test@gmail.com")
        self.assertEqual(info["auth_method"], "consumer")
        self.assertTrue(info["has_refresh"])
        self.assertFalse(info["is_expired"])
        self.assertIsNotNone(info["exp_minutes"])

    def test_load_and_save_profiles_data(self):
        data = {
            "active_profile_id": "acc-1",
            "profiles": [
                {
                    "id": "acc-1",
                    "name": "测试号1",
                    "email": "test1@gmail.com",
                    "credential": {"token": {"refresh_token": "1//abc"}}
                }
            ]
        }
        ok = antigravity_switcher.save_profiles_data(data)
        self.assertTrue(ok)
        self.assertTrue(self.mock_accounts_file.exists())

        loaded = antigravity_switcher.load_profiles_data()
        self.assertEqual(loaded["active_profile_id"], "acc-1")
        self.assertEqual(len(loaded["profiles"]), 1)
        self.assertEqual(loaded["profiles"][0]["name"], "测试号1")

    def test_add_or_update_and_delete_profile(self):
        valid_cred = {
            "token": {
                "access_token": "acc_tok",
                "refresh_token": "1//test_rt",
                "expiry": "2030-01-01T00:00:00Z"
            },
            "id_token_email": "user@gmail.com"
        }
        # 1. 添加新账号
        res = antigravity_switcher.add_or_update_profile("我的测试号", valid_cred)
        self.assertTrue(res["ok"])
        pid = res["id"]

        status = antigravity_switcher.get_antigravity_status()
        self.assertEqual(len(status["profiles"]), 1)
        self.assertEqual(status["profiles"][0]["name"], "我的测试号")
        self.assertEqual(status["profiles"][0]["email"], "user@gmail.com")

        # 2. 修改该账号
        res2 = antigravity_switcher.add_or_update_profile("改名测试号", valid_cred, profile_id=pid)
        self.assertTrue(res2["ok"])
        status2 = antigravity_switcher.get_antigravity_status()
        self.assertEqual(status2["profiles"][0]["name"], "改名测试号")

        # 3. 删除该账号
        del_res = antigravity_switcher.delete_antigravity_profile(pid)
        self.assertTrue(del_res["ok"])
        status3 = antigravity_switcher.get_antigravity_status()
        self.assertEqual(len(status3["profiles"]), 0)

    @patch("antigravity_switcher.read_raw_credential")
    def test_save_current_as_profile(self, mock_read):
        mock_read.return_value = {
            "token": {
                "access_token": "tok_curr",
                "refresh_token": "1//curr_rt"
            },
            "id_token_email": "current_active@gmail.com"
        }
        res = antigravity_switcher.save_current_as_profile("当前大号")
        self.assertTrue(res["ok"])
        self.assertEqual(res["email"], "current_active@gmail.com")

        status = antigravity_switcher.get_antigravity_status()
        self.assertEqual(len(status["profiles"]), 1)
        self.assertEqual(status["profiles"][0]["name"], "当前大号")

    @patch("antigravity_switcher.kill_antigravity_clients")
    @patch("antigravity_switcher.launch_antigravity_desktop")
    @patch("antigravity_switcher.write_raw_credential")
    @patch("antigravity_switcher.read_raw_credential")
    def test_switch_antigravity_account(self, mock_read, mock_write, mock_launch, mock_kill):
        mock_read.return_value = None
        mock_write.return_value = True
        mock_launch.return_value = True
        mock_kill.return_value = True

        target_cred = {
            "token": {"refresh_token": "1//target"},
            "id_token_email": "target@gmail.com"
        }
        res = antigravity_switcher.add_or_update_profile("目标账号", target_cred, profile_id="target-pid")
        self.assertTrue(res["ok"])

        switch_res = antigravity_switcher.switch_antigravity_account("target-pid", restart=True)
        self.assertTrue(switch_res["ok"])
        self.assertEqual(switch_res["switched_to"], "目标账号")
        mock_kill.assert_called_once()
        mock_write.assert_called_once_with(target_cred)
        mock_launch.assert_called_once()

    def test_reorder_and_move_profiles(self):
        c1 = {"id_token_email": "1@gmail.com"}
        c2 = {"id_token_email": "2@gmail.com"}
        c3 = {"id_token_email": "3@gmail.com"}

        antigravity_switcher.add_or_update_profile("账号1", c1, profile_id="p1")
        antigravity_switcher.add_or_update_profile("账号2", c2, profile_id="p2")
        antigravity_switcher.add_or_update_profile("账号3", c3, profile_id="p3")

        # 批量排序重排为 p3, p1, p2
        res = antigravity_switcher.reorder_antigravity_profiles(["p3", "p1", "p2"])
        self.assertTrue(res["ok"])
        st = antigravity_switcher.get_antigravity_status()
        self.assertEqual([p["id"] for p in st["profiles"]], ["p3", "p1", "p2"])

        # 将 p2 上移
        res_up = antigravity_switcher.move_antigravity_profile("p2", "up")
        self.assertTrue(res_up["ok"])
        st2 = antigravity_switcher.get_antigravity_status()
        self.assertEqual([p["id"] for p in st2["profiles"]], ["p3", "p2", "p1"])

        # 将 p1 置顶
        res_top = antigravity_switcher.move_antigravity_profile("p1", "top")
        self.assertTrue(res_top["ok"])
        st3 = antigravity_switcher.get_antigravity_status()
        self.assertEqual([p["id"] for p in st3["profiles"]], ["p1", "p3", "p2"])

    @patch("antigravity_switcher.exchange_rt_for_tokens")
    def test_refresh_credential_if_needed(self, mock_exchange):
        mock_exchange.return_value = {
            "ok": True,
            "email": "test@gmail.com",
            "credential": {
                "token": {
                    "access_token": "new_access_token",
                    "refresh_token": "1//valid_rt",
                    "expiry": "2030-01-01T01:00:00Z",
                    "expires_in": 3600,
                },
                "id_token_email": "test@gmail.com",
            },
        }
        expired_cred = {
            "token": {
                "access_token": "old_access_token",
                "refresh_token": "1//valid_rt",
                "expiry": "2020-01-01T00:00:00Z",
            },
            "id_token_email": "test@gmail.com",
        }
        new_cred, did_refresh = antigravity_switcher.refresh_credential_if_needed(expired_cred, min_minutes=5)
        self.assertTrue(did_refresh)
        self.assertEqual(new_cred["token"]["access_token"], "new_access_token")
        mock_exchange.assert_called_once_with("1//valid_rt")

    def test_parse_quota_summary(self):
        raw_quota = {
            "groups": [
                {
                    "displayName": "Gemini Models",
                    "buckets": [
                        {
                            "bucketId": "gemini-weekly",
                            "displayName": "Weekly Limit Remaining",
                            "window": "weekly",
                            "remainingFraction": 0.85,
                            "resetTime": "2026-12-01T08:00:00Z",
                            "description": "Weekly refresh in 6 days"
                        },
                        {
                            "bucketId": "gemini-5h",
                            "displayName": "Five Hour Limit Remaining",
                            "window": "5h",
                            "remainingFraction": 0.42,
                            "resetTime": "2026-11-24T12:00:00Z",
                            "description": "5h refresh in 2 hours"
                        }
                    ]
                },
                {
                    "displayName": "Claude and GPT models",
                    "buckets": [
                        {
                            "bucketId": "3p-weekly",
                            "window": "weekly",
                            "remainingFraction": 1.0
                        },
                        {
                            "bucketId": "3p-5h",
                            "window": "5h",
                            "remainingFraction": 0.95,
                            "resetTime": "2026-11-24T12:30:00Z"
                        }
                    ]
                }
            ]
        }
        res = antigravity_switcher.parse_quota_summary(raw_quota)
        self.assertEqual(res["gemini_5h_pct"], 42.0)
        self.assertEqual(res["gemini_5h_reset"], "2026-11-24T12:00:00Z")
        self.assertIsNotNone(res["gemini_5h_reset_epoch"])
        self.assertEqual(res["gemini_weekly_pct"], 85.0)
        self.assertEqual(res["tp_5h_pct"], 95.0)
        self.assertEqual(res["tp_weekly_pct"], 100.0)

    @patch("antigravity_switcher._fetch_remote_quota_for_token")
    def test_get_antigravity_quota_mocked(self, mock_fetch):
        mock_fetch.return_value = {
            "groups": [
                {
                    "displayName": "Gemini Models",
                    "buckets": [
                        {
                            "bucketId": "gemini-5h",
                            "window": "5h",
                            "remainingFraction": 0.9,
                            "resetTime": "2026-11-24T15:00:00Z"
                        }
                    ]
                }
            ]
        }
        cred = {
            "token": {"access_token": "valid_token_xyz_123"},
            "id_token_email": "test_quota@gmail.com"
        }
        antigravity_switcher.add_or_update_profile("额度测试号", cred, profile_id="pq-1")
        quota_res = antigravity_switcher.get_antigravity_quota("pq-1", force=True)
        self.assertTrue(quota_res["ok"])
        self.assertEqual(quota_res["id"], "pq-1")
        self.assertEqual(quota_res["summary"]["gemini_5h_pct"], 90.0)

    def test_parse_quota_summary_models_fallback(self):
        from datetime import datetime, timezone, timedelta
        now = datetime.now(timezone.utc)
        reset_5h = (now + timedelta(hours=4, minutes=30)).isoformat().replace("+00:00", "Z")
        reset_7d = (now + timedelta(days=6, hours=20)).isoformat().replace("+00:00", "Z")

        # Pro 账号：groups 只有 3p，Gemini 从 models 兜底
        raw_pro = {
            "tier_id": "g1-pro-tier",
            "groups": [
                {
                    "displayName": "Claude and GPT models",
                    "buckets": [
                        {"bucketId": "3p-5h", "window": "5h", "remainingFraction": 1.0},
                        {"bucketId": "3p-weekly", "window": "weekly", "remainingFraction": 0.5, "resetTime": reset_7d},
                    ],
                }
            ],
            "models": {
                "tab_flash_lite_preview": {"remainingFraction": 1.0},
                "gemini-4-hydrogen-sonar": {"quotaInfo": {"remainingFraction": 0.936, "resetTime": reset_5h}},
                "gemini-3-flash": {"quotaInfo": {"remainingFraction": 0.936, "resetTime": reset_5h}},
            },
        }
        res_pro = antigravity_switcher.parse_quota_summary(raw_pro)
        self.assertEqual(res_pro["tier"], "g1-pro-tier")
        self.assertEqual(res_pro["gemini_5h_pct"], 93.6)
        self.assertIsNone(res_pro["gemini_weekly_pct"])
        self.assertEqual(res_pro["tp_5h_pct"], 100.0)
        self.assertEqual(res_pro["tp_weekly_pct"], 50.0)

        # Pro 满血账号：models 仅返回 1.0 + 5h 重置时，绝不臆测周限额为 100%
        raw_pro_full = {
            "tier_id": "g1-pro-tier",
            "groups": [],
            "models": {
                "gemini-3-flash": {"quotaInfo": {"remainingFraction": 1.0, "resetTime": reset_5h}},
            },
        }
        res_pro_full = antigravity_switcher.parse_quota_summary(raw_pro_full)
        self.assertEqual(res_pro_full["gemini_5h_pct"], 100.0)
        self.assertIsNone(res_pro_full["gemini_weekly_pct"])

        # Free 账号：models 的 7 天重置归入 gemini_weekly_pct
        raw_free = {
            "tier_id": "free-tier",
            "groups": [],
            "models": {
                "gemini-3-flash": {"quotaInfo": {"remainingFraction": 0.88, "resetTime": reset_7d}},
            },
        }
        res_free = antigravity_switcher.parse_quota_summary(raw_free)
        self.assertIsNone(res_free["gemini_5h_pct"])
        self.assertEqual(res_free["gemini_weekly_pct"], 88.0)

    @patch("antigravity_switcher.exchange_rt_for_tokens")
    @patch("antigravity_switcher._fetch_remote_quota_for_token")
    def test_403_breaker_stops_retries_and_rt_refresh(self, mock_fetch, mock_exchange):
        mock_fetch.return_value = {"_error_code": 403, "_error_msg": "TOS_VIOLATION"}
        cred = {
            "token": {
                "access_token": "valid_token_xyz_123",
                "refresh_token": "1//rt_xyz",
                "expiry": "2030-01-01T00:00:00Z",
            },
            "id_token_email": "blocked@gmail.com",
        }
        antigravity_switcher.add_or_update_profile("熔断号", cred, profile_id="p-403")
        r1 = antigravity_switcher.get_antigravity_quota("p-403", force=True)
        self.assertFalse(r1["ok"])
        self.assertTrue(r1.get("blocked"))
        mock_exchange.assert_not_called()
        self.assertEqual(mock_fetch.call_count, 1)

        # 熔断期间即使 force=True 也不再请求上游
        r2 = antigravity_switcher.get_antigravity_quota("p-403", force=True)
        self.assertFalse(r2["ok"])
        self.assertTrue(r2.get("blocked"))
        self.assertEqual(mock_fetch.call_count, 1)

    @patch("antigravity_switcher._fetch_remote_quota_for_token")
    def test_standby_accounts_not_queried_without_force(self, mock_fetch):
        mock_fetch.return_value = {
            "tier_id": "g1-pro-tier",
            "groups": [],
            "models": {"gemini-3-flash": {"quotaInfo": {"remainingFraction": 1.0}}},
        }
        c1 = {"token": {"access_token": "valid_active_111", "expiry": "2030-01-01T00:00:00Z"}, "id_token_email": "a1@gmail.com"}
        c2 = {"token": {"access_token": "valid_standby_222", "expiry": "2030-01-01T00:00:00Z"}, "id_token_email": "a2@gmail.com"}
        antigravity_switcher.add_or_update_profile("活跃号", c1, profile_id="p-act")
        antigravity_switcher.add_or_update_profile("备用号", c2, profile_id="p-std")

        res = antigravity_switcher.get_all_antigravity_quotas(force=False, active_id="p-act")
        self.assertTrue(res["quotas"]["p-act"]["ok"])
        self.assertFalse(res["quotas"]["p-std"]["ok"])
        self.assertTrue(res["quotas"]["p-std"].get("not_fetched"))
        self.assertEqual(mock_fetch.call_count, 1)

        # 手动 force=True 时串行补查全部账号
        res_force = antigravity_switcher.get_all_antigravity_quotas(force=True, active_id="p-act")
        self.assertTrue(res_force["quotas"]["p-act"]["ok"])
        self.assertTrue(res_force["quotas"]["p-std"]["ok"])
        self.assertEqual(mock_fetch.call_count, 3)

    @patch("antigravity_switcher._fetch_remote_quota_for_token")
    def test_incomplete_quota_without_gemini_not_cached(self, mock_fetch):
        mock_fetch.return_value = {
            "tier_id": "g1-pro-tier",
            "groups": [
                {
                    "displayName": "Claude and GPT models",
                    "buckets": [{"bucketId": "3p-5h", "window": "5h", "remainingFraction": 1.0}],
                }
            ],
        }
        c1 = {"token": {"access_token": "valid_tok_incomplete", "expiry": "2030-01-01T00:00:00Z"}, "id_token_email": "inc@gmail.com"}
        antigravity_switcher.add_or_update_profile("残缺号", c1, profile_id="p-inc")

        r1 = antigravity_switcher.get_antigravity_quota("p-inc", force=True)
        self.assertTrue(r1["ok"])
        self.assertIsNone(r1["summary"]["gemini_5h_pct"])
        self.assertIsNone(r1["summary"]["gemini_weekly_pct"])
        self.assertNotIn("p-inc", antigravity_switcher._AG_QUOTA_CACHE)


if __name__ == "__main__":
    unittest.main()
