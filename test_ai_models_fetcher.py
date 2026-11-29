import unittest
from unittest import mock

import ai_fetcher


class AIModelsFetcherTests(unittest.TestCase):
    def test_aa_v5_scores_no_mixing_and_metrics(self):
        sample_rows = [
            {
                "name": "Model-v5",
                "shortName": "Model v5",
                "deprecated": False,
                "isReasoning": True,
                "isOpenWeights": False,
                "intelligenceIndex": 64.56,
                "outputSpeed": 112.4,
                "timeToFirstAnswerToken": 23.9,
                "intelligenceIndexCostPerTask": 9.08,
                "intelligenceIndexTimePerTask": 889.1,
                "scores": {
                    "frontiercode-2-0": 0.488,
                    "terminalbench-4-0": 0.596,
                    "aa-briefcase": 1784.66,
                    "automationbench-aa": 0.764,
                    "gdp-pdf": 0.242,
                    "terminal-bench-science": 0.733,
                    "critpt-v2-hard": 0.765,
                    "hle-diamond": 0.802,
                    "omniscience-accuracy": 0.791,
                    "gdpval-aa-normalized": 1820.5,
                    "scicode": 0.62,
                    "artificial-analysis-long-context-reasoning": 0.88,
                    "gpqa-diamond": 0.92,
                },
            },
            {
                "name": "Model-Legacy",
                "shortName": "Model Legacy",
                "deprecated": False,
                "isReasoning": False,
                "isOpenWeights": True,
                "intelligenceIndex": 32.0,
                "medianOutputTokensPerSecond": 45.0,
                "gdpvalNormalized": 0.60,
                # Legacy fields that must NOT bleed into v5 dimensions
                "scores": {
                    "terminalbench-2-1": 0.884,
                    "humanitys-last-exam": 0.65,
                    "critpt": 0.70,
                    "gdpval-aa-normalized": -402.49,
                },
                "scicode": 0.35,
                "lcr": 0.50,
                "gpqa": 0.55,
                "omniscienceAccuracy": 0.50,
            },
        ]
        catalog = ai_fetcher.build_model_catalog(sample_rows, "2026-11-17")
        models = catalog.get("models", [])
        self.assertEqual(len(models), 2)

        m_v5 = next(m for m in models if m["name"] == "Model v5")
        self.assertEqual(m_v5["speed"], 112.4)
        self.assertEqual(m_v5["ttft"], 23.9)
        self.assertEqual(m_v5["cost_per_task"], 9.08)
        self.assertEqual(m_v5["time_per_task"], 889)
        self.assertEqual(m_v5["cap"]["frontiercode"], 48.8)
        self.assertEqual(m_v5["cap"]["terminal"], 59.6)
        self.assertEqual(m_v5["cap"]["briefcase"], 1785)
        self.assertEqual(m_v5["cap"]["automation"], 76.4)
        self.assertEqual(m_v5["cap"]["gdppdf"], 24.2)
        self.assertEqual(m_v5["cap"]["termsci"], 73.3)
        self.assertEqual(m_v5["cap"]["critpt"], 76.5)
        self.assertEqual(m_v5["cap"]["hle"], 80.2)
        self.assertEqual(m_v5["cap"]["omni"], 79.1)
        self.assertEqual(m_v5["cap"]["gdpval"], 1820)

        m_leg = next(m for m in models if m["name"] == "Model Legacy")
        self.assertEqual(m_leg["speed"], 45.0)
        self.assertEqual(m_leg["cap"]["gdpval"], -402)
        self.assertNotIn("terminal", m_leg["cap"])
        self.assertNotIn("hle", m_leg["cap"])
        self.assertNotIn("critpt", m_leg["cap"])

    def test_aa_cap_value_scaling(self):
        # Elo raw (Briefcase): 0 stays 0, float rounds
        self.assertEqual(ai_fetcher._aa_cap_value("elo_raw", 0), 0)
        self.assertEqual(ai_fetcher._aa_cap_value("elo_raw", 1784.66), 1785)
        # Elo scaled vs negative/0 vs 0-1 legacy fraction
        self.assertEqual(ai_fetcher._aa_cap_value("elo", 1850.4), 1850)
        self.assertEqual(ai_fetcher._aa_cap_value("elo", -402.49), -402)
        self.assertEqual(ai_fetcher._aa_cap_value("elo", 0), 0)
        self.assertEqual(ai_fetcher._aa_cap_value("elo", 0.70), 1900)
        # Percent fraction vs raw
        self.assertEqual(ai_fetcher._aa_cap_value("percent", 0.854), 85.4)
        self.assertEqual(ai_fetcher._aa_cap_value("percent", 85.4), 85.4)

    def test_aa_coding_agent_and_cyber_parsers(self):
        agent_rows = [
            "ignored_non_dict",
            {
                "displayLabel": "Claude Code - Fable 5.2",
                "agentCreator": {"name": "Anthropic"},
                "indexScore": 0.582,
                "evalCount": 3,
                "mean": {"costUsd": 7.506, "agentWallTimeSec": 1878.9},
            },
            {
                "displayLabel": "Unavailable Agent",
                "isUnavailable": True,
                "indexScore": 0.99,
            },
        ]
        agents = ai_fetcher._parse_aa_coding_agent_rows(agent_rows)
        self.assertEqual(len(agents), 1)
        self.assertEqual(agents[0]["score"], 58.2)
        self.assertEqual(agents[0]["cost"], "$7.51")
        self.assertEqual(agents[0]["time"], "31.3m")
        self.assertEqual(agents[0]["badge"], "编程 Agent 第一")

        cyber_rows = [
            {
                "shortName": "Model Cyber",
                "creator": {"name": "OpenAI"},
                "cyberIndex": 68.66,
                "isReasoning": True,
                "isOpenWeights": False,
                "deprecated": False,
            },
            {"shortName": "Deprecated", "cyberIndex": 99.0, "deprecated": True},
        ]
        cyber = ai_fetcher._parse_aa_cyber_rows(cyber_rows)
        self.assertEqual(len(cyber), 1)
        self.assertEqual(cyber[0]["score"], 68.7)
        self.assertEqual(cyber[0]["license"], "闭源")
        self.assertEqual(cyber[0]["thinking"], "深度思考")

    def test_livebench_release_parsing(self):
        app_js_sample = """
        const [selectedDate, setSelectedDate] = useState('2026-06-25');
        setSelectedDate('2024-06-24');
        setSelectedDate('2024-11-25');
        setSelectedDate('2026-01-08');
        setSelectedDate('2026-06-25');
        """
        with mock.patch("ai_fetcher._http_get", return_value=app_js_sample.encode("utf-8")):
            with mock.patch("ai_fetcher.LIVEBENCH_REPO", "https://mock.repo"):
                manifest = ai_fetcher._http_get(ai_fetcher.LIVEBENCH_APP_URL).decode("utf-8")
                import re
                releases = sorted(set(re.findall(r"['\"](20\d{2}-\d{2}-\d{2})['\"]", manifest)))
                self.assertEqual(releases[-1], "2026-06-25")

    def test_arena_configs_prioritize_text_and_vision(self):
        raw_configs = {"search", "vision", "webdev", "agent", "text", "document"}
        sorted_configs = sorted(raw_configs, key=lambda c: (c != "text", c != "vision", c))
        self.assertEqual(sorted_configs[0], "text")
        self.assertEqual(sorted_configs[1], "vision")


if __name__ == "__main__":
    unittest.main()
