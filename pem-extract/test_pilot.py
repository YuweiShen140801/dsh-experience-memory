import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import pilot


class PilotTests(unittest.TestCase):
    def setUp(self):
        self.events = json.loads((pilot.BASE / "pilot01/sample.json").read_bytes())["events"]
        self.item = {
            "record": dict(kind="workflow", title="test", when="test", preconditions=[],
                           unless=[], content=["test"], expectedEffect="test", checks=["test"]),
            "evidence": [{"event": "L35.3", "quote": "pnpm check:web"},
                         {"event": "L36.1", "quote": "0 errors and 0 warnings"}]
        }

    def check_item(self):
        return pilot.validate(json.dumps({"candidates": [self.item]}), self.events)

    def test_empty_and_valid(self):
        self.assertEqual(pilot.validate('{"candidates":[]}', self.events)["candidates"], [])
        self.assertEqual(self.check_item()["candidates"], [self.item])

    def test_partial_pair(self):
        self.item["evidence"][0]["event"] = "L6.3"
        with self.assertRaisesRegex(ValueError, "pair"):
            self.check_item()

    def test_bogus_quote(self):
        self.item["evidence"][1]["quote"] = "different result"
        with self.assertRaisesRegex(ValueError, "Quote"):
            self.check_item()

    def test_non_pem_record(self):
        self.item["record"]["kind"] = "fact"
        with self.assertRaisesRegex(ValueError, "kind"):
            self.check_item()

    def test_no_tool_use(self):
        with tempfile.TemporaryDirectory(dir=pilot.BASE) as d:
            with self.assertRaisesRegex(ValueError, "tool use"):
                pilot.extract('{"type":"tool_call","tool":"bash"}', self.events, Path(d))
            self.assertFalse((Path(d) / "candidates.json").exists())

    def test_non_linear_data(self):
        with self.assertRaisesRegex(ValueError, "branch"):
            pilot.pi_turn(b'{"type":"custom","id":"a","parentId":"missing"}')

    def test_batch_offline(self):
        stream = json.dumps({"type": "final", "text": '{"candidates":[]}'})
        with tempfile.TemporaryDirectory(dir=pilot.BASE) as d:
            root = Path(d)
            for name in ["pilot02", pilot.PROMPTS["v2"]]:
                (root/name).symlink_to(pilot.BASE/name)
            with patch.object(pilot, "BASE", root), patch.object(subprocess, "run") as mock, \
                    patch.object(pilot, "headless_env", return_value={"DEEPSEEK_MODEL":"test"}):
                mock.return_value = subprocess.CompletedProcess([], 0, stream, "")
                pilot.batch()
                pilot.batch()
                self.assertEqual(mock.call_count, 2)
                self.assertEqual(len({c.kwargs["cwd"] for c in mock.call_args_list}), 2)
                self.assertEqual(len({c.kwargs["input"] for c in mock.call_args_list}), 2)
                for call in mock.call_args_list:
                    events = json.loads(call.kwargs["input"].split("历史轨迹 JSON\n")[1])
                    self.assertIsInstance(events, list)
                    self.assertNotIn("预期不提取", call.kwargs["input"])
                    self.assertNotIn("reference_answer", call.kwargs["input"])
                self.assertEqual(len(list((root/"runs").glob("*/candidates.json"))), 2)

    def test_headless_offline(self):
        stream = "\n".join(map(json.dumps, [
            {"type": "thinking", "text": "ignored"},
            {"type": "status", "phase": "step_end", "usage": {"outputTokens": 25}},
            {"type": "final", "text": json.dumps({"candidates": [self.item]})}]))
        with tempfile.TemporaryDirectory(dir=pilot.BASE) as d:
            root = Path(d)
            for name in ["pilot01", *pilot.PROMPTS.values(), "no-tools.patch.yml", "provider.patch.yml"]:
                (root/name).symlink_to(pilot.BASE/name)
            (root / ".env.local").write_text(
                "DEEPSEEK_API_KEY=mock-key\nDEEPSEEK_BASE_URL=http://localhost/v1\nDEEPSEEK_MODEL=mock-model\n")
            with patch.object(pilot, "BASE", root), patch.object(subprocess, "run") as mock:
                mock.return_value = subprocess.CompletedProcess([], 0, stream, "")
                pilot.run()
                mock.assert_called_once()
                self.assertEqual(mock.call_args.kwargs["env"]["DEEPSEEK_API_KEY"], "mock-key")
                self.assertIn(str(root / "provider.patch.yml"), mock.call_args.args[0])
                self.assertIn("read-only", mock.call_args.args[0])
                self.assertNotIn("reference_answer", mock.call_args.kwargs["input"])
                first = mock.call_args.kwargs["input"]
                pilot.run("v2")
                second = mock.call_args.kwargs["input"]
                self.assertNotEqual(first, second)
                self.assertEqual(first.split("历史轨迹 JSON\n")[1], second.split("历史轨迹 JSON\n")[1])
            reports = {}
            for folder in (root/"runs").iterdir():
                meta = json.loads((folder/"run.json").read_text())
                reports[meta["prompt_version"]] = meta
                self.assertEqual(meta["count"], 1)
                self.assertNotIn("ignored", (folder/"response.json").read_text())
            self.assertEqual(set(reports), {"v1", "v2"})
            self.assertEqual(reports["v1"]["sample_sha256"], reports["v2"]["sample_sha256"])
            self.assertNotEqual(reports["v1"]["prompt_sha256"], reports["v2"]["prompt_sha256"])
