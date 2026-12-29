import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from experiments.autonomous import loop
from experiments.autonomous.tests.mock_server import MockOpenAIServer

RECORD = dict(kind="strategy", title="核对库存目录", when="需要核对库存目录时", preconditions=[],
              unless=[], content=["先查看索引表再定位货架"], checks=["核实货架编号"], expectedEffect="避免读错文件")
REPLY = dict(candidates=[dict(record=RECORD, evidence_ids=["r2"])])


def pair(observe, key, status):
    observe(dict(type="tool_call", callId=key, tool="read", input={"file_path": "data"}))
    observe(dict(type="tool_result", callId=key, status=status, result="observed"))
    observe(dict(type="status", phase="step_end"))


class Tests(unittest.TestCase):
    def setUp(self):
        loop.ROOT.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=loop.ROOT)
        self.addCleanup(self.temp.cleanup)
        self.lab = Path(self.temp.name)
        (self.lab / "work").mkdir()

    def test_end(self):
        trace = loop.Trace("query")
        self.assertIsNone(trace.trigger(True))
        pair(trace.observe, "a", "success")
        self.assertIsNone(trace.trigger())
        self.assertEqual(trace.trigger(True), "task_end")
        with self.assertRaises(ValueError):
            pair(trace.observe, "a", "ok")

    def test_only_errors(self):
        trace = loop.Trace("token=private1234")
        pair(trace.observe, "a", "error")
        self.assertNotIn("private1234", str(trace.events))
        self.assertIsNone(trace.trigger(True))

    def test_invalid_evidence(self):
        def invoke(folder, prompt, provider, *, extraction, observe):
            if extraction:
                return json.dumps(REPLY)
            pair(observe, "a", "success")
            return "answer"
        with patch.object(loop, "invoke", invoke):
            answer, result = loop.run(self.lab, "query", {})
        self.assertEqual(answer, "answer")
        self.assertEqual(result["errors"], ["extract:ValueError"])
        self.assertFalse(list(self.lab.rglob("published.json")))

    def test_aborted(self):
        def invoke(folder, prompt, provider, *, extraction, observe):
            pair(observe, "a", "error")
            pair(observe, "b", "success")
            raise RuntimeError("aborted")
        with patch.object(loop, "invoke", invoke), patch.object(loop, "learn", return_value=[]) as learn:
            with self.assertRaises(RuntimeError):
                loop.run(self.lab, "query", {})
            learn.assert_called_once()
        self.assertFalse(list(self.lab.rglob("published.json")))


class LocalDSH(unittest.TestCase):
    def test_wire(self):
        loop.runtime.verify_runtime()
        server = MockOpenAIServer()
        provider = dict(DEEPSEEK_API_KEY="dummy", DEEPSEEK_BASE_URL=server.start(), DEEPSEEK_MODEL="mock")
        self.addCleanup(server.close)
        loop.ROOT.mkdir(parents=True, exist_ok=True)
        lab = Path(tempfile.mkdtemp(dir=loop.ROOT))
        print("offline", lab, flush=True)
        work = lab / "work"
        work.mkdir()
        (work / "index.txt").write_text("货架 12")
        def scenario(n, body):
            messages = body["messages"]
            if "历史轨迹 JSON" in str(messages):
                reply = REPLY if "第一次" in str(messages) else {"candidates": []}
                return dict(kind="text", text=loop.encode(reply))
            if RECORD["content"][0] in str(messages) and not any(m["role"] == "tool" for m in messages):
                return dict(kind="tool_calls", calls=[dict(name="read", id="call_index",
                            arguments={"file_path": "index.txt"})])
            if "第一次" in str(messages):
                i = sum(m["role"] == "tool" for m in messages)
                if i < 2:
                    return dict(kind="tool_calls", calls=[dict(name="read", id=f"call_{i}",
                                arguments={"file_path": ["missing.txt", "index.txt"][i]})])
            return dict(kind="text", text="done")
        server.set_scenario(scenario)
        _, a = loop.run(lab, "第一次核对库存目录", provider)
        self.assertEqual(a["trigger"], "success_after_error", a)
        self.assertEqual(a["published"], 1, a)
        self.assertTrue(any("货架 12" in str(b["messages"]) and "历史轨迹 JSON" in str(b["messages"])
                            for b in server.requests))
        for query, baseline, expected in [("再次核对库存目录", False, True), ("再次核对库存目录", True, False),
                                          ("撰写会议纪要", False, False)]:
            server.set_scenario(scenario)
            _, b = loop.run(lab, query, provider, baseline=baseline)
            self.assertEqual(len(server.requests), 3 if expected else 1)
            if expected:
                self.assertIn("货架 12", str(server.requests[1]["messages"]))
                self.assertEqual(b["task_metrics"]["statuses"], ["completed"])
                self.assertEqual(b["trigger"], "task_end")
                self.assertEqual(b["published"], 0)
                self.assertFalse(b["errors"])
                self.assertNotIn(RECORD["content"][0], str(server.requests[2]["messages"]))
            else:
                self.assertIsNone(b["trigger"])
            self.assertEqual(RECORD["content"][0] in str(server.requests[0]["messages"]), expected)
            self.assertEqual(bool(b["supplied"]), expected)
        other = lab / "other"
        (other / "work").mkdir(parents=True)
        foreign = other / "tasks" / "foreign"
        foreign.mkdir(parents=True)
        original = lab / "tasks" / a["task"] / "published.json"
        (foreign / "published.json").write_text(original.read_text())
        self.assertIsNone(loop.recall(other, "核对库存目录"))
