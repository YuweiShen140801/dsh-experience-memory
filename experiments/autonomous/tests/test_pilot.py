import unittest
from unittest.mock import patch
from experiments.autonomous import pilot as p
from experiments.autonomous.tests.mock_server import MockOpenAIServer


class Pilot(unittest.TestCase):
    def test_stop(self):
        with patch.object(p.loop, "run", return_value=("23", dict(task="stub", published=0,
                  supplied=None, total_tokens=0, errors=[]))) as run, patch.object(p, "metrics", return_value={"correct": True}):
            result = p.execute({"DEEPSEEK_MODEL": "mock"}, "mock")
            self.assertEqual(result["status"], "stopped:A")
            run.assert_called_once()

    def test_local(self):
        server = MockOpenAIServer()
        provider = dict(DEEPSEEK_API_KEY="dummy", DEEPSEEK_BASE_URL=server.start(), DEEPSEEK_MODEL="mock")
        self.addCleanup(server.close)
        def scenario(n, body):
            text = str(body["messages"])
            if "历史轨迹 JSON" in text:
                record = dict(kind="strategy", title="核算库存", when="核算有效库存总件数",
                              preconditions=[], unless=[], content=["按批次先取最新修订"], checks=["确认撤销状态"],
                              expectedEffect="防止误计")
                return dict(kind="text", text=p.loop.encode(dict(candidates=[dict(record=record, evidence_ids=["r1"])])))
            if "读书会" in text:
                return dict(kind="text", text="R308")
            if not any(m["role"] == "tool" for m in body["messages"]):
                return dict(kind="tool_calls", calls=[dict(name="read", id="call_1",
                            arguments={"file_path": "rules.md"})])
            return dict(kind="text", text="23" if "北仓" in text else "41")
        server.set_scenario(scenario)
        result = p.execute(provider, "mock")
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["comparison"]["b_supplied"])
        self.assertFalse(result["comparison"]["c_supplied"])
        self.assertFalse(result["cases"]["B_OFF"]["supplied"])
        self.assertEqual(sum("历史轨迹 JSON" in str(b["messages"]) for b in server.requests), 1)
        self.assertTrue(all(r["correct"] for r in result["cases"].values()))
        self.assertEqual(result["cases"]["B_ON"]["read_attempts"], ["rules.md"])
