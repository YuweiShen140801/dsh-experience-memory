import json
import unittest
from pathlib import Path

from experiments.autonomous import benefit as b
from experiments.autonomous.tests.mock_server import MockOpenAIServer

GOLD = [[46, ["A1","A5","A6"]], [32,["B2","B4","B6"]], [52,["C4","C6","C7"]],
        [47,["D1","D2","D5","D8"]], [55,["E2","E3","E4"]], [69,["F2","F3","F7","F8"]]]


class Benefit(unittest.TestCase):
    def test_grade(self):
        for i, gold in enumerate(GOLD):
            self.assertEqual(b.fixture(i)[2], gold)
            self.assertTrue(b.grade(json.dumps([gold[0], gold[1][::-1]]),gold)["correct"])
            for raw in ["bad","[]","41",json.dumps([gold[0],gold[1]*2]),json.dumps([0,gold[1]])]:
                self.assertFalse(b.grade(raw,gold)["correct"])

    def test_native(self):
        server = MockOpenAIServer()
        provider = dict(DEEPSEEK_API_KEY="dummy", DEEPSEEK_BASE_URL=server.start(), DEEPSEEK_MODEL="mock")
        self.addCleanup(server.close)
        seen, sources = [], []
        def scenario(step, body):
            messages = body["messages"]
            text = str(messages)
            if "evidence_ids" in text:
                content = messages[-1]["content"]
                data = json.loads(content if isinstance(content,str) else content[0]["text"])
                sources.extend(Path(json.loads(e["args"])["file_path"]).name for e in data["evidence"] if "args" in e)
                record = dict(kind="strategy", title="核算库存", when="核算有效库存总件数时",
                              preconditions=[], unless=[], content=["先按批次取最新记录再剔除撤销"],
                              checks=["复核合计"],expectedEffect="避免重算")
                return dict(kind="text",text=json.dumps(dict(candidates=[
                    dict(record=record,evidence_ids=[e["id"] for e in data["evidence"]])])))
            if "北仓" in text:
                calls = sum(m["role"] == "tool" for m in messages)
                if calls < 3:
                    return dict(kind="tool_calls",calls=[dict(name="read",id=f"call_{calls}",
                        arguments={"file_path":["rules.md","ledger.csv","summary.txt"][calls]})])
                return dict(kind="text",text="先取最新修订再剔除撤销，避免重复计入。复核一致。\n23")
            arm = ("PEM" if "按批次取最新记录" in text else "GENERAL" if b.GENERAL in text else "OFF")
            i = next(i for i, (site,_,_) in enumerate(b.DATA) if site+"仓" in text)
            seen.append((i,arm))
            correct = (arm=="PEM") == (i<4)
            return dict(kind="text",text=json.dumps(GOLD[i] if correct else [0,[]]))
        server.set_scenario(scenario)
        report = b.execute(provider,"mock")
        self.assertEqual(report["status"], "completed")
        self.assertEqual(sources,["rules.md","ledger.csv","summary.txt"])
        self.assertEqual(len(set(seen)),18)
        self.assertEqual(len(server.requests),23)
        self.assertEqual(report["comparison"]["applicable"]["vs_OFF"],dict(wins=4,losses=0))
        self.assertEqual(report["comparison"]["exception"]["vs_GENERAL"],dict(wins=0,losses=2))
        self.assertIsNone(report["recall_preflight"]["unrelated"])

    def test_layered_preflight(self):
        from experiments.autonomous.layered import replay as layered_replay
        if not layered_replay.DEFAULT_PREFLIGHT_SOURCE.exists():
            self.skipTest("Frozen benefit-live A session not present")
        server = MockOpenAIServer()
        provider = dict(DEEPSEEK_API_KEY="dummy", DEEPSEEK_BASE_URL=server.start(), DEEPSEEK_MODEL="mock")
        self.addCleanup(server.close)
        def scenario(step, body):
            data = json.loads(body["messages"][-1]["content"])
            tool_ids = [e["id"] for e in data["evidence"] if "tool" in e]
            return dict(kind="text", text=json.dumps(dict(
                kind="method",
                title="库存修订核算",
                refs=tool_ids,
                when="核算仓库有效库存总件数时",
                unless="当地采用回退制或其他特殊口径时",
                action="先按批次取修订号最大的记录，再排除状态为撤销的批次，不要直接采用汇总数。",
                check="逐行核对计入行号与合计件数是否一致",
                basis="rules.md 与 ledger.csv 显示需按最新修订号过滤撤销项",
            ), ensure_ascii=False))
        server.set_scenario(scenario)
        report = layered_replay.preflight_extract(provider, "mock")
        self.assertEqual(report["status"], "ready_for_1b")
        self.assertEqual(report["level"], "trial")
        self.assertEqual(report["access_level"], "trial")
        self.assertEqual(report["recall_preflight"]["applicable_hits"], 4)
        self.assertFalse(report["recall_preflight"]["unrelated_hit"])
        self.assertEqual(len(server.requests), 1)

    def test_layered_benefit(self):
        server = MockOpenAIServer()
        provider = dict(DEEPSEEK_API_KEY="dummy", DEEPSEEK_BASE_URL=server.start(), DEEPSEEK_MODEL="mock")
        self.addCleanup(server.close)
        seen, sources = [], []
        def scenario(step, body):
            messages = body["messages"]
            text = str(messages)
            if "判断历史材料是否包含能改变未来行动的经验" in text:
                content = messages[-1]["content"]
                data = json.loads(content if isinstance(content, str) else content[0]["text"])
                tool_ev = [e for e in data["evidence"] if "tool" in e]
                sources.extend(Path(json.loads(e["args"])["file_path"]).name for e in tool_ev)
                return dict(kind="text", text=json.dumps(dict(
                    kind="method",
                    title="库存修订核算",
                    refs=[e["id"] for e in tool_ev],
                    when="核算仓库有效库存总件数时",
                    unless="当地规则改为回退制时",
                    action="先按批次取最新记录再剔除撤销批次",
                    check="复核合计与行号",
                    basis="规则与明细均要求按修订号筛选",
                ), ensure_ascii=False))
            if "北仓" in text:
                calls = sum(m["role"] == "tool" for m in messages)
                if calls < 3:
                    return dict(kind="tool_calls", calls=[dict(name="read", id=f"call_{calls}",
                        arguments={"file_path": ["rules.md", "ledger.csv", "summary.txt"][calls]})])
                # Deliberately uses the phrasing that v0.6.1 rejected as weak_signal.
                return dict(kind="text", text="复核结果：核算正确。\n23")
            arm = ("PEM" if "按批次取最新记录" in text else "GENERAL" if b.GENERAL in text else "OFF")
            i = next(i for i, (site, _, _) in enumerate(b.DATA) if site + "仓" in text)
            seen.append((i, arm))
            correct = (arm == "PEM") == (i < 4)
            return dict(kind="text", text=json.dumps(GOLD[i] if correct else [0, []]))
        server.set_scenario(scenario)
        report = b.execute(provider, "mock", policy="layered")
        self.assertEqual(report["status"], "completed")
        self.assertEqual(report["policy"], "layered")
        self.assertEqual(sources, ["rules.md", "ledger.csv", "summary.txt"])
        self.assertEqual(len(set(seen)), 18)
        self.assertEqual(len(server.requests), 23)
        self.assertEqual(report["comparison"]["applicable"]["vs_OFF"], dict(wins=4, losses=0))
        self.assertEqual(report["comparison"]["exception"]["vs_GENERAL"], dict(wins=0, losses=2))
        self.assertIsNone(report["recall_preflight"]["unrelated"])
