"""Run the packaged plugin in fresh DSH processes without the Python memory loop."""
import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

from experiments.autonomous import runtime
from experiments.autonomous.tests.mock_server import MockOpenAIServer


class Plugin(unittest.TestCase):
    def test_native(self):
        runtime.verify_runtime()
        root = runtime.BASE / "runs"
        root.mkdir(exist_ok=True)
        lab = Path(tempfile.mkdtemp(dir=root, prefix="plugin-"))
        print("plugin test", lab, flush=True)
        home, work = lab / "home", lab / "work"
        home.mkdir()
        work.mkdir()
        (work / "index.txt").write_text("库存以最新批次明细为准")
        server = MockOpenAIServer()
        provider = dict(DEEPSEEK_API_KEY="dummy", DEEPSEEK_BASE_URL=server.start(), DEEPSEEK_MODEL="mock")
        self.addCleanup(server.close)
        env = runtime.environment(home, provider)
        env["PEM_TEST_WORK"] = str(work)
        plugin = runtime.BASE.parents[1] / "plugin"
        patch = home / "test.yml"
        fixture = Path(__file__).with_name("workspace.mjs").resolve()
        tools = (runtime.CONFIG / "tools.patch.yml").read_text().splitlines()
        patch.write_text("\n".join(line for line in tools if not line.startswith("- {id: tool-fs,")) +
                         f"\n- insert:\n    - id: workspace\n      name: '@deepseek-ai/dsh-workspace'\n"
                         f"    - id: pem-test-workspace\n      name: '{fixture}'\n")

        def dsh(*args, query=None):
            result = subprocess.run([runtime.DSH_BIN, *args], cwd=work, env=env,
                                    capture_output=True, text=True, input=query, timeout=50)
            self.assertEqual(result.returncode, 0, result.stderr[-1200:] + result.stdout[-350:])
            return result

        dsh("plugin", "--profile", "headless", "add", "--offline", "--store-dir",
            str(home / ".pnpm-store"), "file:" + str(plugin))
        record = dict(kind="strategy", title="核对库存", when="核对库存时", preconditions=[],
                      unless=[], content=["先看索引再按批次检查"], checks=["复核件数"], expectedEffect="防重")
        def scenario(step, body):
            text = str(body["messages"])
            if "evidence_ids" in text:
                return dict(kind="text", text=json.dumps(dict(candidates=[
                    dict(record=record, evidence_ids=["r1"])]), ensure_ascii=False))
            if ("北仓" in text or record["content"][0] in text) and not any(
                    m["role"] == "tool" for m in body["messages"]):
                return dict(kind="tool_calls", calls=[dict(name="read", id="call_1",
                            arguments={"file_path": "index.txt"})])
            return dict(kind="text", text="done")

        report = {}
        def run(query):
            started = time.monotonic()
            server.set_scenario(scenario)
            r = dsh("headless", "--patch", str(runtime.CONFIG / "provider.patch.yml"), "--patch",
                    str(patch), "--json", "--permission-mode", "read-only", "--approval-policy",
                    "never", "-", query=query)
            (lab / (query + ".log")).write_text(r.stderr)
            self.assertTrue(server.requests, r.stderr[-600:])
            self.assertTrue(any(t["function"]["name"] == "experience_search"
                                for t in server.requests[0]["tools"]), r.stderr[-600:])
            messages = [str(b["messages"]) for b in server.requests]
            report[query] = dict(mock_requests=len(messages), mock_tokens=server.tokens,
                                 extraction=sum("evidence_ids" in m for m in messages),
                                 supplied=record["content"][0] in messages[0],
                                 elapsed_ms=round(1000 * (time.monotonic() - started)))
            (lab / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
            return messages

        first = run("核对库存北仓")
        self.assertEqual(len(first), 3)
        self.assertIn("库存以最新批次明细为准", first[-1])
        self.assertIn("evidence_ids", first[-1])
        def stored():
            return list(json.loads((home / "storages/pem.json").read_text())["tables"]["items"].values())
        item, = stored()
        self.assertEqual(item["createdBy"], "automatic")
        self.assertEqual(item["evidenceCalls"], ["call_1"])
        self.assertEqual(item["state"], "candidate")
        second = run("核对库存南仓")
        self.assertEqual(len(second), 3)
        self.assertEqual(stored(), [item])
        self.assertIn("未审核", second[0])
        self.assertIn(record["content"][0], second[0])
        self.assertIn("库存以最新批次明细为准", second[1])
        self.assertNotIn(record["content"][0], second[-1])
        self.assertNotIn(record["content"][0], run("安排会议日程")[0])
        other = lab / "other"
        other.mkdir()
        work = other
        env["PEM_TEST_WORK"] = str(other)
        self.assertNotIn(record["content"][0], run("核对库存西仓")[0])
