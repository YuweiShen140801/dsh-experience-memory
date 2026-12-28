"""Offline unit tests for `experiments/common/harness.py` (no DSH execution or network)."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from experiments.common import harness as h


class HarnessTests(unittest.TestCase):
    def test_refuses_official_dsh_home_and_subpaths(self) -> None:
        official = Path.home() / ".dsh"
        with self.assertRaises(ValueError):
            h.assert_isolated_dsh_home(official)
        with self.assertRaises(ValueError):
            h.assert_isolated_dsh_home(official / "profiles" / "headless")
        with self.assertRaises(ValueError):
            h.assert_isolated_dsh_home(Path.home())

    def test_build_probation_item_and_validation(self) -> None:
        spec = {
            "kind": "workflow",
            "title": "分页复用",
            "when": "位置分页取全列表",
            "preconditions": ["数据稳定"],
            "unless": ["游标分页"],
            "content": ["首次即保存原始页"],
            "expectedEffect": "减少重复请求",
            "checks": ["唯一 ID 完整"],
        }
        item = h.build_experience_item(spec, "ws-1", state="probation", now="2026-12-25T00:00:00Z")
        self.assertEqual(item["state"], "probation")
        self.assertEqual(item["version"], 1)
        self.assertEqual(item["createdBy"], "manual")
        self.assertEqual(item["workspaceId"], "ws-1")
        self.assertEqual(len(item["reviewHistory"]), 1)
        self.assertEqual(item["reviewHistory"][0]["action"], "accept")
        self.assertEqual(item["reviewHistory"][0]["reviewedBy"], "dsh_approval")

        cand = h.build_experience_item(spec, "ws-1", state="candidate", now="2026-12-25T00:00:00Z")
        self.assertEqual(cand["reviewHistory"], [])

        with self.assertRaises(ValueError):
            h.build_experience_item({**spec, "kind": "unknown"}, "ws-1")
        with self.assertRaises(ValueError):
            h.build_experience_item({**spec, "content": []}, "ws-1")
        with self.assertRaises(ValueError):
            h.build_experience_item(spec, "  ws-1 ")

    def test_seed_experiences_requires_registered_workspace(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            dsh_home = root / "dsh-home"
            ws = root / "ws1"
            ws.mkdir()
            with self.assertRaises(ValueError):
                h.seed_experiences(dsh_home, ws, [])

            ws_json = dsh_home / "storages" / "workspace.json"
            ws_json.parent.mkdir(parents=True)
            ws_json.write_text(
                json.dumps(
                    {
                        "unit": {"name": "workspace", "version": 2},
                        "global": {"initialized": True, "workspaceIds": ["ws-uuid-1"]},
                        "tables": {"workspaces": {"ws-uuid-1": {"path": str(ws.resolve()), "title": "ws1"}}},
                    }
                ),
                encoding="utf-8",
            )
            seeded = h.seed_experiences(
                dsh_home,
                ws,
                [
                    {
                        "kind": "pitfall",
                        "title": "标题",
                        "when": "触发条件",
                        "content": ["步骤一"],
                        "expectedEffect": "效果",
                    }
                ],
            )
            self.assertEqual(seeded["workspace_id"], "ws-uuid-1")
            pem_data = json.loads((dsh_home / "storages" / "pem.json").read_text(encoding="utf-8"))
            self.assertEqual(len(pem_data["tables"]["items"]), 1)

    def test_audit_session_rows_extracts_pem_calls_and_usage(self) -> None:
        rows = [
            {"type": "session", "id": "session-1", "cwd": "/tmp/ws1", "isSeeded": False},
            {"type": "turn/start", "time": 1000, "data": {}},
            {"type": "step/start", "time": 1001, "data": {}},
            {
                "type": "request/header",
                "time": 1002,
                "data": {
                    "header": {
                        "config": {"model": "mock-m", "provider": "pem-gateway"},
                        "tools": [{"name": "bash"}, {"name": "experience_search"}, {"name": "experience_get"}],
                    }
                },
            },
            {
                "type": "tool/call",
                "time": 1010,
                "data": {"callId": "c1", "name": "experience_search", "arguments": {"query": "分页"}},
            },
            {
                "type": "tool/result",
                "time": 1020,
                "data": {
                    "turn": 1,
                    "step": 1,
                    "message": {
                        "role": "tool",
                        "toolCallId": "c1",
                        "isError": False,
                        "content": [{"type": "text", "text": '{"count":1}'}],
                    },
                },
            },
            {
                "type": "assistant/message",
                "time": 1030,
                "data": {"usage": {"inputTokens": 100, "outputTokens": 20, "cacheReadTokens": 50, "totalTokens": 170}},
            },
            {"type": "turn/end", "time": 1500, "data": {"reason": {"kind": "completed"}}},
        ]
        audit = h.audit_session_rows(rows)
        self.assertTrue(audit["completed"])
        self.assertEqual(audit["turn_ms"], 500)
        self.assertEqual(audit["pem_tools_exposed"], ["experience_get", "experience_search"])
        self.assertEqual(len(audit["pem_calls"]), 1)
        self.assertEqual(audit["pem_calls"][0]["result_text"], '{"count":1}')
        self.assertEqual(audit["usage"]["totalTokens"], 170)
        self.assertFalse(audit["has_session_title_llm"])

    def test_appworld_prompt_has_no_pem_hint(self) -> None:
        from experiments.transfer import appworld_runner as aw

        prompt = aw.build_task_prompt(
            {
                "task_id": "demo_1",
                "instruction": "List my top 3 songs on Spotify.",
                "datetime": "2023-05-18 12:00:00",
                "allowed_apps": ["spotify"],
                "supervisor": {
                    "first_name": "Alex",
                    "last_name": "Lee",
                    "email": "alex@example.com",
                    "phone_number": "1234567890",
                },
            }
        )
        self.assertIn("appworld_execute", prompt)
        self.assertNotIn("experience_", prompt)
        self.assertNotIn("PEM", prompt)


if __name__ == "__main__":
    unittest.main()
