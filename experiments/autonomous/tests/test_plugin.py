"""Run packaged PEM v0.8 in fresh real DSH 0.4.0-rc.1 processes without Python memory orchestration."""
import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

from experiments.autonomous import runtime
from experiments.autonomous.benchmark import EXTRACT_MARKER
from experiments.autonomous.tests.mock_server import MockOpenAIServer


class Plugin(unittest.TestCase):
    def test_native_v091(self):
        runtime.verify_runtime()
        root = runtime.BASE / "runs"
        root.mkdir(exist_ok=True)
        lab = Path(tempfile.mkdtemp(dir=root, prefix="plugin-v091-"))
        print("plugin v0.9.1 test", lab, flush=True)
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
        patch.write_text(
            "\n".join(line for line in tools if not line.startswith("- {id: tool-fs,"))
            + "\n- insert:\n    - id: workspace\n      name: '@deepseek-ai/dsh-workspace'\n"
            + f"    - id: pem-test-workspace\n      name: '{fixture}'\n"
        )

        def dsh(*args, query=None, fail=False):
            result = subprocess.run(
                [runtime.DSH_BIN, *args], cwd=work, env=env,
                capture_output=True, text=True, input=query, timeout=60,
            )
            if fail:
                self.assertIn("synthetic stage failure", result.stdout + result.stderr)
            else:
                self.assertEqual(result.returncode, 0, result.stderr[-1200:] + result.stdout[-350:])
            return result

        dsh("plugin", "--profile", "headless", "add", "--offline", "--store-dir",
            str(home / ".pnpm-store"), "file:" + str(plugin))

        def stored():
            path = home / "storages/pem.json"
            return list(json.loads(path.read_text())["tables"]["items"].values()) if path.exists() else []

        before_failure = []
        def scenario(step, body):
            sys_text = str(body["messages"][0].get("content", ""))
            last_raw = body["messages"][-1]["content"]
            last_text = last_raw if isinstance(last_raw, str) else last_raw[0]["text"]

            # 1. Lightweight semantic reranker (auto mode, multi-select)
            if "经验适用性筛选器" in sys_text:
                payload = json.loads(last_text)
                q = payload["query"]
                if "发票" in q:
                    return dict(kind="text", text=json.dumps({"selected": []}))
                if "双方法召回" in q:
                    return dict(kind="text", text=json.dumps({"selected": [c["id"] for c in payload["candidates"]]}))
                return dict(kind="text", text=json.dumps({"selected": [payload["candidates"][0]["id"]]}))

            # 1.5 Macro workflow extraction
            if "项目级/领域级工作流经验" in sys_text:
                return dict(kind="text", text=json.dumps({"decisions": [], "more": False}))

            # 2. Layered extraction with Top-3 existing context (skip / add / merge / supersede)
            if EXTRACT_MARKER in sys_text:
                payload = json.loads(last_text)
                task = payload["task"]
                tool_ids = [e["id"] for e in payload["evidence"] if "tool" in e]
                existing = payload.get("existing", [])
                if "双方法验证" in task:
                    decisions = [dict(action="add", kind="method", title=title, refs=[tool_ids[-1]],
                                      when=title, steps=[title], checks=["检查读取结果"], basis="重试成功")
                                 for title in ["核对文件位置", "读取最新批次明细"]]
                    return dict(kind="text", text=json.dumps(dict(decisions=decisions, more=False)))
                if "核对库存北仓" in task:
                    return dict(kind="text", text=json.dumps({
                        "action": "add", "kind": "method", "title": "核对库存顺序",
                        "refs": tool_ids, "when": "核对仓库库存记录时", "unless": ["本地规则另有说明"],
                        "steps": ["先查目录索引再逐批核对明细"], "checks": ["独立复核有效总数"],
                        "basis": "重试读取索引后成功获取规则",
                        "retrieval": {"zh": ["核对库存"], "en": ["inventory reconciliation"]},
                    }, ensure_ascii=False))
                if "南仓补充例外" in task and existing:
                    return dict(kind="text", text=json.dumps({
                        "action": "merge", "targetId": existing[0]["id"], "kind": "method",
                        "title": "核对库存顺序与例外", "refs": tool_ids,
                        "when": "核对仓库库存记录时", "unless": ["回退制仓库口径"],
                        "steps": ["先查目录索引再逐批核对明细并确认口径"], "checks": ["核对口径与总数"],
                        "basis": "新任务补充了回退制例外条件",
                    }, ensure_ascii=False))
                if "改用新库存规范" in task and existing:
                    return dict(kind="text", text=json.dumps({
                        "action": "supersede", "targetId": existing[0]["id"], "kind": "method",
                        "title": "新版库存流水线核对", "refs": tool_ids,
                        "when": "核对仓库库存记录时", "unless": ["历史归档库"],
                        "steps": ["直接按新流水线明细表核对"], "checks": ["核对流水线输出"],
                        "basis": "新规则已取代旧索引方式",
                    }, ensure_ascii=False))
                if "读取缺失配置" in task:
                    return dict(kind="text", text=json.dumps({
                        "action": "add", "kind": "pitfall", "title": "broken_config 缺失避坑",
                        "refs": tool_ids, "when": "调用 read 读取 broken_config 报错时",
                        "unless": ["已手工创建配置文件"],
                        "steps": ["不要反复读取不存在的 broken_config，先列目录确认实际文件名"],
                        "checks": ["确认文件存在后再读取"],
                        "basis": "工具直接返回无法读取 broken_config 错误",
                    }, ensure_ascii=False))
                return dict(kind="text", text=json.dumps({"action": "skip", "reason": "routine"}))

            # 3. Main agent execution
            full_text = str(body["messages"])
            calls = sum(m["role"] == "tool" for m in body["messages"])
            if "双方法验证隐私隔离" in full_text:
                if calls < 3:
                    fname = ["private.txt", "missing.txt", "index.txt"][calls]
                    return dict(kind="tool_calls", calls=[dict(
                        name="read", id=f"call_{calls+1}", arguments={"file_path": fname})])
                return dict(kind="text", text="done")
            if "双方法验证后失败" in full_text and calls >= 2:
                before_failure.append(len(stored()))
                return dict(kind="invalid_request")
            if "双方法验证" in full_text or "核对库存北仓" in full_text or "南仓补充例外" in full_text or "改用新库存规范" in full_text:
                if calls < 2:
                    fname = "missing.txt" if calls == 0 else "index.txt"
                    return dict(kind="tool_calls", calls=[dict(
                        name="read", id=f"call_{calls+1}", arguments={"file_path": fname})])
            elif "读取缺失配置" in full_text or "检查异常配置" in full_text:
                if calls == 0:
                    return dict(kind="tool_calls", calls=[dict(
                        name="read", id="call_err", arguments={"file_path": "broken_config.txt"})])
            elif "普通读取文件" in full_text and calls == 0:
                return dict(kind="tool_calls", calls=[dict(
                    name="read", id="call_single", arguments={"file_path": "index.txt"})])
            return dict(kind="text", text="done")

        report = {}

        def run(query, fail=False):
            started = time.monotonic()
            server.set_scenario(scenario)
            r = dsh("headless", "--patch", str(runtime.CONFIG / "provider.patch.yml"), "--patch",
                    str(patch), "--json", "--permission-mode", "read-only", "--approval-policy",
                    "never", "-", query=query, fail=fail)
            (lab / (query + ".log")).write_text(r.stderr)
            self.assertTrue(server.requests, r.stderr[-600:])
            main_reqs = [
                str(b["messages"]) for b in server.requests
                if "经验适用性筛选器" not in str(b["messages"][0].get("content", ""))
                and EXTRACT_MARKER not in str(b["messages"][0].get("content", ""))
            ]
            rerank_count = sum("经验适用性筛选器" in str(b["messages"][0].get("content", "")) for b in server.requests)
            extract_count = sum(EXTRACT_MARKER in str(b["messages"][0].get("content", "")) for b in server.requests)
            report[query] = dict(
                total_requests=len(server.requests), main_requests=len(main_reqs),
                rerank_calls=rerank_count, extract_calls=extract_count,
                elapsed_ms=round(1000 * (time.monotonic() - started)),
            )
            (lab / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
            return main_reqs, rerank_count, extract_count

        # 1. Learn active tool_method directly (no manual approval)
        main1, rr1, ex1 = run("核对库存北仓")
        self.assertEqual(rr1, 0)
        self.assertEqual(ex1, 1)
        items = stored()
        self.assertEqual(len(items), 1)
        orig_id = items[0]["itemId"]
        self.assertEqual(items[0]["trustLevel"], "active")
        self.assertEqual(items[0]["origin"], "tool_method")
        self.assertEqual(items[0]["policy"], "v0.9.1")

        # 2. Pre-task recall with auto rerank -> compact hint delivered & hit counted
        main2, rr2, ex2 = run("核对库存南仓")
        self.assertEqual(rr2, 1)
        self.assertEqual(ex2, 0)
        self.assertIn("PEM参考｜来源:工具验证方法", main2[0])
        self.assertIn("先查目录索引再逐批核对明细", main2[0])
        self.assertEqual(stored()[0]["stats"]["hits"], 1)

        self.assertEqual(stored()[0]["retrieval"]["en"], ["inventory reconciliation"])
        main_en, rr_en, ex_en = run("inventory reconciliation")
        self.assertEqual((rr_en, ex_en), (1, 0))
        self.assertIn("先查目录索引再逐批核对明细", main_en[0])

        # 3. Auto rerank returns null -> zero false injection on invoice task
        main3, rr3, _ = run("核对发票记录")
        self.assertNotIn("先查目录索引", main3[0])

        # 4. Economy mode skips isolated single read-only lookup and short text
        _, _, ex4 = run("普通读取文件")
        self.assertEqual(ex4, 0)
        _, _, ex5 = run("你好")
        self.assertEqual(ex5, 0)

        # 5. Learn active tool_pitfall, then verify REAL DSH mid-turn on_error injection!
        _, _, ex_pit = run("读取缺失配置")
        self.assertEqual(ex_pit, 1)
        pit = next(i for i in stored() if i["origin"] == "tool_pitfall")
        self.assertEqual(pit["trustLevel"], "active")

        main_err, rr_err, _ = run("检查异常配置")
        self.assertEqual(len(main_err), 2)
        self.assertNotIn("PEM报错避坑参考", main_err[0])
        self.assertGreaterEqual(rr_err, 1)
        self.assertIn("PEM报错避坑参考｜来源:工具报错教训", main_err[1])
        self.assertIn("不要反复读取不存在的 broken_config", main_err[1])

        # 6. Merge updates existing item (version 1 -> 2, no duplicate)
        run("核对库存南仓补充例外")
        merged = next(i for i in stored() if i["itemId"] == orig_id)
        self.assertEqual(merged["version"], 2)
        self.assertIn("回退制仓库口径", merged["unless"])

        # 7. Supersede disables old item and creates replacement with supersedes link
        run("核对库存改用新库存规范")
        after_sup = stored()
        old_item = next(i for i in after_sup if i["itemId"] == orig_id)
        new_item = next(i for i in after_sup if orig_id in (i.get("supersedes") or []))
        self.assertEqual(old_item["trustLevel"], "disabled")
        self.assertEqual(new_item["trustLevel"], "active")

        # 8. Cross-workspace isolation
        other = lab / "other"
        other.mkdir()
        work = other
        env["PEM_TEST_WORK"] = str(other)
        main_other, rr_other, _ = run("核对库存西仓")
        self.assertEqual(rr_other, 0)
        self.assertNotIn("PEM参考", main_other[0])

        (work / "index.txt").write_text("最新批次明细")
        _, _, count = run("双方法验证")
        self.assertEqual(count, 1)
        self.assertEqual({item["title"] for item in stored() if item["title"] in
                          ("核对文件位置", "读取最新批次明细")}, {"核对文件位置", "读取最新批次明细"})
        phases = ["extract" if EXTRACT_MARKER in str(b["messages"][0]) else "main"
                  for b in server.requests]
        self.assertLess(phases.index("extract"), len(phases) - 1)

        # Multi-item uncapped recall in pre_task within context budget.
        main_multi, rr_multi, _ = run("双方法召回 核对文件位置 读取最新批次明细")
        self.assertEqual(rr_multi, 1)
        self.assertIn("核对文件位置", main_multi[0])
        self.assertIn("读取最新批次明细", main_multi[0])

        # An error on the following main request must not erase the completed stage.
        work = lab / "failure"
        work.mkdir()
        env["PEM_TEST_WORK"] = str(work)
        (work / "index.txt").write_text("最新批次明细")
        prior = {item["itemId"] for item in stored()}
        _, _, count = run("双方法验证后失败", fail=True)
        new = [item for item in stored() if item["itemId"] not in prior]
        self.assertEqual(count, 1)
        self.assertEqual(len(new), 2)
        self.assertEqual({i["title"] for i in new}, {"核对文件位置", "读取最新批次明细"})
        self.assertEqual(before_failure, [len(prior) + 2])
        report["双方法验证后失败"].update(saved_before_error=before_failure[0]-len(prior),
                                         retained_after_exit=len(new), expected_http_status=400)
        (lab / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))

        work = lab / "privacy"
        work.mkdir()
        env["PEM_TEST_WORK"] = str(work)
        (work / "index.txt").write_text("最新批次明细")
        (work / "private.txt").write_text("private-marker user@example.org")
        prior = {item["itemId"] for item in stored()}
        main, _, count = run("双方法验证隐私隔离")
        self.assertTrue(any("private-marker" in req for req in main))
        self.assertEqual(count, 1)
        extract = next(b for b in server.requests if EXTRACT_MARKER in str(b["messages"][0]))
        self.assertNotIn("private-marker", str(extract))
        self.assertNotIn("private.txt", str(extract))
        self.assertNotIn("user@example.org", str(extract))
        new = [item for item in stored() if item["itemId"] not in prior]
        self.assertEqual(len(new), 2)
        self.assertTrue(all(item["evidenceCalls"] == ["call_3"] for item in new))
        report["双方法验证隐私隔离"].update(isolated_results=1, retained_after_exit=len(new))
        (lab / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))

        # Verify persistent diagnostics JSONL was written inside isolated DSH_HOME and redacted PII.
        diag_path = home / "logs" / "pem-diagnostics.jsonl"
        self.assertTrue(diag_path.exists(), "missing pem-diagnostics.jsonl")
        diag_raw = diag_path.read_text()
        self.assertNotIn("private-marker", diag_raw)
        self.assertNotIn("user@example.org", diag_raw)
        diag_rows = [json.loads(line) for line in diag_raw.splitlines() if line.strip()]
        diag_events = {row["event"] for row in diag_rows}
        for ev in ("startup", "extract_trigger", "llm_call", "extract_decision", "persist", "recall", "isolate"):
            self.assertIn(ev, diag_events)

        # Regression: existing 0-byte pem.json must surface storage_malformed in startup diagnostics.
        bad_home = lab / "bad-home"
        (bad_home / "storages").mkdir(parents=True)
        (bad_home / "storages" / "pem.json").write_bytes(b"")
        bad_env = runtime.environment(bad_home, provider)
        bad_env["PEM_TEST_WORK"] = str(work)
        subprocess.run(
            [runtime.DSH_BIN, "plugin", "--profile", "headless", "add", "--offline", "--store-dir",
             str(bad_home / ".pnpm-store"), "file:" + str(plugin)],
            cwd=work, env=bad_env, capture_output=True, text=True, check=True, timeout=60,
        )
        server.set_scenario(scenario)
        res = subprocess.run(
            [runtime.DSH_BIN, "headless", "--patch", str(runtime.CONFIG / "provider.patch.yml"),
             "--patch", str(patch), "--json", "--permission-mode", "read-only",
             "--approval-policy", "never", "-"],
            cwd=work, env=bad_env, capture_output=True, text=True, input="你好", timeout=60,
        )
        self.assertEqual(res.returncode, 0, res.stderr[-600:])
        bad_diag = bad_home / "logs" / "pem-diagnostics.jsonl"
        self.assertTrue(bad_diag.exists())
        bad_rows = [json.loads(line) for line in bad_diag.read_text().splitlines() if line.strip()]
        self.assertTrue(any(
            r.get("event") == "startup"
            and r.get("storageReady") is False
            and r.get("autonomyInstalled") is False
            and r.get("errorClass") == "storage_malformed"
            for r in bad_rows
        ), bad_rows)
        report["0字节损坏库启动诊断"] = dict(storage_malformed_logged=True, entries=len(bad_rows))
        (lab / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
