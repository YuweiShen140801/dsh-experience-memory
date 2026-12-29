import json
import unittest

from experiments.autonomous import native_pilot as pilot
from experiments.autonomous.tests.mock_server import MockOpenAIServer


class NativePilot(unittest.TestCase):
    def test_transfer(self):
        server = MockOpenAIServer()
        provider = dict(DEEPSEEK_API_KEY="dummy", DEEPSEEK_BASE_URL=server.start(), DEEPSEEK_MODEL="mock")
        self.addCleanup(server.close)
        seen = []

        def scenario(step, body):
            messages = body["messages"]
            text = str(messages)
            if "evidence_ids" in text:
                seen.append("extract")
                content = messages[-1]["content"]
                data = json.loads(content if isinstance(content, str) else content[0]["text"])
                record = dict(kind="strategy", title="库存核算", when="核算有效库存总件数时",
                              preconditions=[], unless=[], content=["按批次取最新记录再排除撤销"],
                              checks=["复核合计"], expectedEffect="避免重算")
                return dict(kind="text", text=json.dumps(dict(candidates=[
                    dict(record=record, evidence_ids=[e["id"] for e in data["evidence"]])])))
            calls = sum(m["role"] == "tool" for m in messages)
            if not calls:
                seen.append("PEM 历史经验" in text)
            if "读书会" in text:
                return dict(kind="text", text="R308")
            if calls < 2:
                return dict(kind="tool_calls", calls=[dict(name="read", id=f"call_{calls}",
                            arguments={"file_path": ["rules.md", "ledger.csv"][calls]})])
            answer = "先取最新修订再剔除撤销，避免重复计入。D1和D3，复核一致。\n23" if "北仓" in text else "41"
            return dict(kind="text", text=answer)

        server.set_scenario(scenario)
        report = pilot.execute(provider, "mock")
        self.assertEqual(report["status"], "completed", report["cases"])
        self.assertEqual(seen, [False, "extract", False, True, False])
        self.assertTrue(report["comparison"]["b_supplied"])
        self.assertFalse(report["comparison"]["c_supplied"])
        self.assertEqual(report["cases"]["A"]["signals"], ["verified_method"])
        self.assertEqual(report["cases"]["A"]["extraction_completed"], 1)
        self.assertTrue(all(c["correct"] for c in report["cases"].values()))

    def test_plain_read_stops(self):
        server = MockOpenAIServer()
        provider = dict(DEEPSEEK_API_KEY="dummy", DEEPSEEK_BASE_URL=server.start(), DEEPSEEK_MODEL="mock")
        self.addCleanup(server.close)

        def scenario(step, body):
            if step == 1:
                return dict(kind="tool_calls", calls=[dict(name="read", id="call_1",
                            arguments={"file_path": "ledger.csv"})])
            return dict(kind="text", text="23")

        server.set_scenario(scenario)
        report = pilot.execute(provider, "mock")
        self.assertEqual(report["status"], "stopped:A")
        self.assertEqual(report["cases"]["A"]["signals"], ["weak_signal"])
        self.assertEqual(len(server.requests), 2)
