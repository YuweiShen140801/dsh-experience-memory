"""DSH host positive and negative controls. Only model responses are scripted."""
import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

from experiments.autonomous import runtime
from .mock_server import MockOpenAIServer


class NativeControl(unittest.TestCase):
    def test_switches(self):
        runtime.verify_runtime()
        root = runtime.BASE / "runs"
        root.mkdir(exist_ok=True)
        lab = Path(tempfile.mkdtemp(prefix="host-control-", dir=root))
        print(lab, flush=True)
        home, work = lab / "home", lab / "work"
        home.mkdir()
        work.mkdir()
        (work/"index.txt").write_text("构建产物清单以 release.txt 为准")
        (work/"release.txt").write_text("linux-arm64")
        server = MockOpenAIServer()
        url = server.start()
        self.addCleanup(server.close)
        env = runtime.environment(home, dict(DEEPSEEK_API_KEY="dummy", DEEPSEEK_BASE_URL=url,
                                             DEEPSEEK_MODEL="mock", PEM_TEST_WORK=str(work)))
        plugin = runtime.BASE.parents[1] / "plugin"
        subprocess.run([runtime.DSH_BIN,"plugin","--profile","headless","add","--offline",
                        "--store-dir",home/".pnpm-store","file:"+str(plugin)],
                       cwd=work,env=env,check=True,capture_output=True,timeout=60)
        fixture = Path(__file__).with_name("workspace.mjs").resolve()
        base = [s for s in (runtime.CONFIG/"tools.patch.yml").read_text().splitlines()
                if not s.startswith("- {id: tool-fs,")]
        base.extend(["- insert:", "    - id: workspace", "      name: '@deepseek-ai/dsh-workspace'",
                     "    - id: registry", f"      name: '{fixture}'"])
        hint = "先查发布索引，再读取正式清单"
        q1 = "确定本次构建产物的平台。"
        q2 = "检查构建产物对应的平台。"
        report = {}
        def items():
            path = home/"storages/pem.json"
            return json.loads(path.read_text())["tables"]["items"] if path.exists() else {}

        def run(label, task, extract, recall, choose=True):
            patch = lab/(label+".yml")
            patch.write_text("\n".join(base+["- id: pem","  config:",
                "    autoExtract: "+json.dumps(extract),"    autoRecall: "+json.dumps(recall),
                "    errorRecall: "+json.dumps(recall),"    rerank: auto"])+"\n")
            evidence, events = [], []
            def mock(step, body):
                messages = body["messages"]
                system = str(messages[0].get("content",""))
                raw = messages[-1]["content"]
                text = raw if isinstance(raw,str) else raw[0]["text"]
                if "经验适用性筛选器" in system:
                    data = json.loads(text)
                    events.append("rerank:"+data["timing"])
                    return dict(kind="text",text=json.dumps(dict(selected=data["candidates"][0]["id"] if choose else None)))
                if "可迁移经验" in system and "supersede" in system:
                    events.append("extract")
                    evidence.extend(e["id"] for e in json.loads(text)["evidence"] if e.get("tool"))
                    return dict(kind="text",text=json.dumps(dict(action="add",kind="method",title="构建产物核对",
                        refs=evidence,when="检查构建产物的平台",unless=[],steps=[hint],checks=["核对平台"],
                        basis="索引指向正式清单"),ensure_ascii=False))
                events.append("task+hint" if hint in str(messages) else "task")
                calls = sum(m["role"]=="tool" for m in messages)
                if task==q1 and calls<2:
                    return dict(kind="tool_calls",calls=[dict(name="read",id=f"read_{calls}",
                                arguments=dict(file_path=["index.txt","release.txt"][calls]))])
                return dict(kind="text",text="linux-arm64")
            server.set_scenario(mock)
            before = items()
            start = time.monotonic()
            proc=subprocess.run([runtime.DSH_BIN,"headless","--patch",runtime.CONFIG/"provider.patch.yml",
                "--patch",patch,"--json","--permission-mode","read-only","--approval-policy","never","-"],
                env=env,cwd=work,input=task,text=True,capture_output=True,timeout=60)
            (lab/(label+".jsonl")).write_text(proc.stdout)
            (lab/(label+".log")).write_text(proc.stderr)
            self.assertEqual(proc.returncode,0)
            rows=[json.loads(x) for x in proc.stdout.splitlines() if x.strip()]
            calls=[r["tool"] for r in rows if r["type"]=="tool_call"]
            self.assertEqual(calls, ["read","read"] if task==q1 else [])
            self.assertEqual(rows[-1]["reason"]["kind"],"completed")
            report[label]=dict(task=task,events=events,tool_calls=calls,refs=evidence,
                               before=list(before),after=list(items()),mock_tokens=server.tokens,
                               elapsed_ms=round((time.monotonic()-start)*1000))
            (lab/"summary.json").write_text(json.dumps(report,ensure_ascii=False,indent=2))
            return events

        self.assertEqual(run("learn_off",q1,False,True),["task"]*3)
        self.assertEqual(len(items()),0)
        self.assertEqual(run("learn_on",q1,True,True),["task"]*3+["extract"])
        record,=items().values()
        self.assertEqual(record["trustLevel"],"active")
        self.assertEqual(record["createdBy"],"automatic")
        self.assertEqual(len(record["evidenceCalls"]),2)
        self.assertEqual(run("recall_off",q2,False,False),["task"])
        self.assertEqual(run("recall_decline",q2,False,True,False),["rerank:pre_task","task"])
        self.assertEqual(run("recall_on",q2,False,True),["rerank:pre_task","task+hint"])
        self.assertEqual(items()[record["itemId"]]["stats"]["hits"],1)
        self.assertEqual([report[k]["before"] for k in list(report)[2:]],[[record["itemId"]]]*3)
