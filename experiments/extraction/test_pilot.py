import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from experiments.extraction import pilot


class PilotTests(unittest.TestCase):
    def setUp(self):
        self.events = json.loads((pilot.BASE / "datasets/pilot01/sample.json").read_bytes())["events"]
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
        with self.assertRaises(pilot.MissingPair):
            pilot.validate(json.dumps({"candidates":[self.item]}), self.events, review_links=[])

    def test_result_only_links_are_review_only(self):
        self.item["evidence"] = self.item["evidence"][1:]
        with self.assertRaises(pilot.MissingPair):
            self.check_item()
        links = []
        text = json.dumps({"candidates":[self.item]})
        self.assertEqual(pilot.validate(text, self.events, review_links=links)["candidates"], [self.item])
        self.assertEqual(links, [{"candidate":1, "result":"L36.1", "call":"L35.3", "tool":"bash"}])
        for invalid in ("L37.3", "missing", "L9.2", "L35.2"):
            broken = [dict(e, call=invalid) if e["id"] == "L36.1" else e for e in self.events]
            with self.assertRaisesRegex(ValueError, "Invalid tool link"):
                pilot.validate(text, broken, review_links=[])
        self.item["evidence"][0]["quote"] = "absent"
        with self.assertRaisesRegex(ValueError, "Quote not found"):
            pilot.validate(json.dumps({"candidates":[self.item]}), self.events, review_links=[])

    def test_review_only_batch_does_not_resubmit(self):
        self.item["evidence"] = [{"event":"L15.1","quote":"No results for"}]
        reply = json.dumps({"candidates":[self.item]})
        stream = json.dumps({"type":"final","text":reply,"reason":{"kind":"completed"}})
        with tempfile.TemporaryDirectory(dir=pilot.BASE) as d:
            root = Path(d)
            for name in ("datasets", "common", "extraction"):
                (root/name).symlink_to(pilot.BASE/name)
            with patch.object(pilot, "BASE", root), patch.object(subprocess, "run") as mock, \
                    patch.object(pilot, "headless_env", return_value={"DEEPSEEK_MODEL":"test"}):
                mock.return_value = subprocess.CompletedProcess([], 0, stream, "")
                pilot.batch(version="v3")
                pilot.batch(version="v3")
                mock.assert_called_once()
            folder = next((root/"runs").iterdir())
            self.assertFalse(list(folder.rglob("candidates.json")))
            self.assertEqual(json.loads((folder/"run.json").read_bytes())["status"], "failed")
            self.assertEqual(json.loads((folder/"recheck/review-only.json").read_bytes()),json.loads(reply))
            audit = json.loads((folder/"recheck/validation.json").read_bytes())
            self.assertEqual(audit["status"], "needs_review")
            self.assertEqual(audit["links_from_trace"][0]["call"], "L14.2")

    def test_error_message(self):
        self.assertIn("成对", pilot.failure_reason(pilot.MissingPair()))
        self.assertEqual(pilot.failure_reason(ValueError("Bad fields")), "Bad fields")

    def test_bogus_quote(self):
        self.item["evidence"][1]["quote"] = "different result"
        with self.assertRaisesRegex(ValueError, "Quote"):
            self.check_item()

    def test_escaped_argument_requires_exact_value(self):
        cmd = """rg -n '"version"' package.json"""
        event = {"role": "call", "text": json.dumps({"command": cmd})}
        self.assertTrue(pilot.quote_matches(event, cmd))
        self.assertFalse(pilot.quote_matches(event, cmd.replace("version", "versions")))
        self.assertFalse(pilot.quote_matches(event, cmd.replace('"', '')))
        self.assertFalse(pilot.quote_matches(dict(event, role="result"), cmd))
        self.assertFalse(pilot.quote_matches(dict(event, truncated=True), cmd))
        self.assertFalse(pilot.quote_matches(dict(event, text="{"), cmd))

    def test_recheck_and_resume(self):
        plan = json.loads((pilot.BASE/"datasets/pilot02/cases.json").read_bytes())
        raw = (pilot.BASE/"datasets/pilot02"/plan["cases"][0]["file"]).read_bytes()
        sample = json.loads(raw)
        events = {e["id"]: e for e in sample["events"]}
        prompt = (pilot.BASE/"extraction" / pilot.PROMPTS["v2"]).read_text()
        cmd = json.loads(events["L18.2"]["text"])["command"]
        self.assertNotIn(cmd, events["L18.2"]["text"])
        self.item["evidence"] = [{"event":"L18.2", "quote":cmd},
                                 {"event":"L19.1", "quote":"packages/bridge/package.json"}]
        reply = {"candidates":[self.item]}
        response = {"tools":[], "final":[{"text":json.dumps(reply), "reason":{"kind":"completed"}}]}
        meta = dict(status="failed", error="Quote not found in L18.2", group="pilot02",
                    returncode=0, session=sample["session_id"], source_sha256=sample["sha256"],
                    configured_provider="pem-gateway", configured_model="test",
                    sample_sha256=plan["cases"][0]["sha256"], prompt_sha256=plan["prompt_sha256"],
                    input_sha256=pilot.sha256(pilot.task_text(prompt, sample).encode()).hexdigest())
        with tempfile.TemporaryDirectory(dir=pilot.BASE) as d:
            root = Path(d)
            for name in ("datasets", "common", "extraction"):
                (root/name).symlink_to(pilot.BASE/name)
            folder = root/"runs"/"saved"
            folder.mkdir(parents=True)
            pilot.dump(folder/"run.json", meta)
            pilot.dump(folder/"response.json", response)
            with self.assertRaisesRegex(ValueError, "does not match"):
                pilot.recheck(folder, meta, raw, prompt+"changed")
            with patch.object(pilot, "BASE", root), patch.object(pilot, "submit") as mock, \
                    patch.object(pilot, "headless_env", return_value={"DEEPSEEK_MODEL":"test"}):
                pilot.batch(offline=True)
                mock.assert_not_called()
                pilot.batch()
                mock.assert_called_once()
                self.assertEqual(pilot.sha256(mock.call_args.args[0]).hexdigest(), plan["cases"][1]["sha256"])
            self.assertEqual(json.loads((folder/"run.json").read_bytes()), meta)
            self.assertEqual(json.loads((folder/"response.json").read_bytes()), response)
            self.assertEqual(json.loads((folder/"recheck/candidates.json").read_bytes()), reply)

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
            for name in ("datasets", "common", "extraction"):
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

    def test_v3_only_retests_first_case(self):
        stream = json.dumps({"type": "final", "text": '{"candidates":[]}'})
        with tempfile.TemporaryDirectory(dir=pilot.BASE) as d:
            root = Path(d)
            for name in ("datasets", "common", "extraction"):
                (root/name).symlink_to(pilot.BASE/name)
            with patch.object(pilot, "BASE", root), patch.object(subprocess, "run") as mock, \
                    patch.object(pilot, "headless_env", return_value={"DEEPSEEK_MODEL":"test"}):
                mock.return_value = subprocess.CompletedProcess([], 0, stream, "")
                pilot.batch()
                pilot.batch(offline=True, version="v3")
                self.assertEqual(mock.call_count, 2)
                pilot.batch(version="v3")
                pilot.batch(version="v3")
                pilot.batch()
                self.assertEqual(mock.call_count, 3)
                v2, _, v3 = [c.kwargs["input"].split("历史轨迹 JSON\n") for c in mock.call_args_list]
                self.assertNotEqual(v2[0], v3[0])
                self.assertEqual(v2[1], v3[1])

    def test_headless_offline(self):
        stream = "\n".join(map(json.dumps, [
            {"type": "thinking", "text": "ignored"},
            {"type": "status", "phase": "step_end", "usage": {"outputTokens": 25}},
            {"type": "final", "text": json.dumps({"candidates": [self.item]})}]))
        with tempfile.TemporaryDirectory(dir=pilot.BASE) as d:
            root = Path(d)
            for name in ("datasets", "common", "extraction"):
                (root/name).symlink_to(pilot.BASE/name)
            (root / ".env.local").write_text(
                "DEEPSEEK_API_KEY=mock-key\nDEEPSEEK_BASE_URL=http://localhost/v1\nDEEPSEEK_MODEL=mock-model\n")
            with patch.object(pilot, "BASE", root), patch.object(subprocess, "run") as mock:
                mock.return_value = subprocess.CompletedProcess([], 0, stream, "")
                pilot.run()
                mock.assert_called_once()
                self.assertEqual(mock.call_args.kwargs["env"]["DEEPSEEK_API_KEY"], "mock-key")
                self.assertIn(str(root / "common/provider.patch.yml"), mock.call_args.args[0])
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
