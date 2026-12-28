"""E3-04 primary comparison invariants. No DSH or network needed."""
import unittest
from unittest.mock import patch

from experiments.transfer import appworld_runner as aw


def result(arm, success):
    tools = {"appworld_execute"}
    if arm == "W+P":
        tools.update(aw.PEM_TOOLS)
    return {
        "task_id": "task_2", "arm": arm, "experiment_name": "test-" + arm,
        "prompt_sha256": "same prompt", "w_sha256": "same context",
        "returncode": 0, "elapsed_ms": 200,
        "evaluation": {"success": success, "api_call_count": 3},
        "audit": {
            "completed": True, "w_verified": True, "models": ["demo"], "providers": ["local"],
            "all_tools": sorted(tools), "tool_counts": {"appworld_execute": 1},
            "usage": {}, "assistant_messages": 2, "steps": 2,
        },
    }


class PairTests(unittest.TestCase):
    def test_shared_context_no_retrieval_hint(self):
        meta = dict(supervisor=dict(first_name="X", last_name="Y", phone_number="0", email="a@b"),
                    datetime="now", instruction="List songs")
        prompt = aw.build_task_prompt(meta)
        self.assertNotIn("weimates_context", prompt)
        self.assertNotIn("experience_", prompt)
        self.assertNotIn("PEM", prompt)

    @unittest.skipUnless((aw.h.REPO_ROOT.parent / "nanobot-http-service").is_dir(), "requires local Weimates")
    def test_weimates_selection_and_budget(self):
        snapshot = {"profile": "Concise replies", "memory": (
            '<!-- mem:id="one" title="Spotify" -->hidden-album-data<!-- /mem -->'
            '<!-- mem:id="two" title="Calendar" -->hidden-event-data<!-- /mem -->')}
        hit = aw.freeze_w(snapshot, "Spotify")["text"]
        self.assertIn("hidden-album-data", hit)
        self.assertNotIn("hidden-event-data", hit)
        miss = aw.freeze_w(snapshot, "weather")["text"]
        self.assertIn("Spotify", miss)
        self.assertNotIn("hidden-album-data", miss)
        limited = aw.freeze_w(dict(snapshot, budget_tokens=8), "Spotify")["text"]
        self.assertNotIn("hidden-album-data", limited)

    def test_missing_snapshot_or_target_as_source_stops_before_setup(self):
        with patch.object(aw.h, "init_isolated_dsh_home") as init:
            for context, source in ((" ", "learn"), ("snapshot", "target"), ("snapshot", "")):
                with self.assertRaises(ValueError):
                    aw.run_pair("target", source_id=source, w_snapshot={"profile": context, "memory": ""}, experiences=[],
                                base_url="", api_key="", model="test")
            init.assert_not_called()

    def test_delta_is_treatment_minus_baseline_even_without_search(self):
        for w, wp, delta in [(False, True, 1), (True, False, -1), (True, True, 0), (False, False, 0)]:
            summary = aw.compare_pair(result("W", w), result("W+P", wp))
            self.assertEqual(summary["success_delta"], delta)
            self.assertIsNone(summary["arms"]["W"]["total_tokens"])
            self.assertEqual(summary["arms"]["W+P"]["pem_searches"], 0)

    def test_mismatched_inputs_are_not_pairs(self):
        for key in ("task_id", "prompt_sha256", "w_sha256", "arm"):
            wp = result("W+P", True)
            wp[key] = "other"
            with self.subTest(key=key), self.assertRaises(ValueError):
                aw.compare_pair(result("W", False), wp)

    def test_rejects_tool_leaks_and_incomplete_runs(self):
        for key, value in (("all_tools", ["appworld_execute", "experience_get"]),
                           ("completed", False), ("w_verified", False), ("models", ["other"]),
                           ("tool_counts", {"experience_search": 1})):
            w = result("W", False)
            w["audit"][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                aw.compare_pair(w, result("W+P", True))

    def test_missing_state_after_execution_is_not_a_model_loss(self):
        w = result("W", False)
        w["evaluation"]["error"] = "No state saved"
        with self.assertRaises(ValueError):
            aw.compare_pair(w, result("W+P", True))
        w["audit"]["tool_counts"] = {}
        self.assertEqual(aw.compare_pair(w, result("W+P", True))["success_delta"], 1)
