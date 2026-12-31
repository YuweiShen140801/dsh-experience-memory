"""Unit tests and offline real-DSH end-to-end verification for benchmark.py."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from experiments.autonomous import benchmark as bm
from experiments.autonomous.tests.mock_server import MockOpenAIServer


class TestBenchmarkUnit(unittest.TestCase):
    def test_fixtures_and_cli_validators(self):
        l_tasks = {t["id"]: t for t in bm.learn_tasks()}
        e_tasks = {t["id"]: t for t in bm.eval_tasks()}
        self.assertEqual(set(l_tasks), {"L1_learn", "L2_learn"})
        self.assertEqual(set(e_tasks), {"E1_lookup", "E2_unrelated", "E3_config_audit", "E4_cli_pitfall"})

        # Verify both CLI scripts fail with E_STRICT_ENV on raw invocation and match gold on strict invocation.
        for task, script, target in (
            (l_tasks["L2_learn"], "verify_release.py", "bundles/alpha"),
            (e_tasks["E4_cli_pitfall"], "audit_package.py", "packages/omega"),
        ):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                for rel, content in task["files"].items():
                    p = root / rel
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(content, encoding="utf-8")

                raw = subprocess.run(
                    [sys.executable, script, target],
                    cwd=root, capture_output=True, text=True, check=False,
                )
                self.assertNotEqual(raw.returncode, 0)
                self.assertIn("E_STRICT_ENV", raw.stderr)

                env = {**os.environ, "AUDIT_SCHEMA": "v2"}
                ok = subprocess.run(
                    [sys.executable, script, "--target", target, "--mode", "normalized", "--format", "json"],
                    cwd=root, env=env, capture_output=True, text=True, check=True,
                )
                data = json.loads(ok.stdout)
                self.assertEqual(str(data["verified_score"]), task["gold"])

    def test_grade_answer(self):
        self.assertTrue(bm.grade_answer("52", "52", "exact_int"))
        self.assertFalse(bm.grade_answer("答案是 52", "52", "exact_int"))
        self.assertTrue(bm.grade_answer("核对完成\n135\n", "135", "last_line_int"))
        self.assertFalse(bm.grade_answer("135\n说明", "135", "last_line_int"))
        self.assertTrue(bm.grade_answer("B402", "B402", "exact_token"))
        self.assertFalse(bm.grade_answer("", "B402", "exact_token"))

    def test_parse_usage_variants(self):
        u1 = bm.parse_usage({
            "prompt_tokens": 4200,
            "completion_tokens": 180,
            "total_tokens": 4380,
            "prompt_tokens_details": {"cached_tokens": 3840},
            "completion_tokens_details": {"reasoning_tokens": 90},
        })
        self.assertEqual(u1["cached_tokens"], 3840)
        self.assertEqual(u1["uncached_prompt_tokens"], 360)
        self.assertEqual(u1["reasoning_tokens"], 90)

        u2 = bm.parse_usage({
            "prompt_tokens": 1000,
            "prompt_cache_hit_tokens": 600,
            "completion_tokens": 50,
            "total_tokens": 1050,
        })
        self.assertEqual(u2["cached_tokens"], 600)
        self.assertEqual(u2["uncached_prompt_tokens"], 400)

    def test_classify_request_and_sidecar_decision(self):
        main_body = {
            "messages": [
                {"role": "system", "content": "You are a helpful agent."},
                {"role": "user", "content": "hello"},
                {"role": "user", "content": "[PEM参考｜来源:工具验证方法｜非权威]\n标题: test"},
            ],
            "tools": [
                {"type": "function", "function": {"name": "read", "parameters": {}}},
                {"type": "function", "function": {"name": "experience_search", "parameters": {}}},
            ],
        }
        info = bm.classify_request(main_body)
        self.assertEqual(info["role"], "main_agent")
        self.assertEqual(info["tools_count"], 2)
        self.assertEqual(info["pem_tools_count"], 1)
        self.assertTrue(info["has_pem_hint"])
        self.assertEqual(info["pem_hint_timing"], "pre_task")

        rerank_body = {
            "messages": [
                {"role": "system", "content": bm.RERANK_MARKER + "\n只输出 JSON"},
                {"role": "user", "content": json.dumps({"timing": "on_error", "candidates": [{"id": "x"}]})},
            ],
        }
        r_info = bm.classify_request(rerank_body)
        self.assertEqual(r_info["role"], "pem_rerank")
        self.assertEqual(r_info["sub_kind"], "on_error")
        self.assertEqual(r_info["candidate_count"], 1)

        extract_body = {
            "messages": [
                {"role": "system", "content": bm.EXTRACT_MARKER},
                {"role": "user", "content": json.dumps({"route": "tools", "existing": [], "evidence": [{"id": "r1"}]})},
            ],
        }
        e_info = bm.classify_request(extract_body)
        self.assertEqual(e_info["role"], "pem_extraction")
        self.assertEqual(e_info["sub_kind"], "tools")
        self.assertEqual(bm.parse_sidecar_decision("pem_rerank", '```json\n{"selected":"abc"}\n```'), {"selected": "abc"})
        self.assertEqual(
            bm.parse_sidecar_decision("pem_extraction", '{"action":"skip","reason":"routine"}'),
            {"action": "skip", "kind": None, "reason": "routine"},
        )

    def test_schedule_counterbalancing_and_aggregation(self):
        tasks = bm.eval_tasks()
        sched = bm.build_eval_schedule(tasks, repeats=2, include_pem_off=False)
        # E1(3) + E2(3) + E3(2) + E4(2) = 10 per repeat -> 20 total
        self.assertEqual(len(sched), 20)
        e3_r1 = [arm for rep, t, arm in sched if rep == 1 and t["id"] == "E3_config_audit"]
        e3_r2 = [arm for rep, t, arm in sched if rep == 2 and t["id"] == "E3_config_audit"]
        self.assertEqual(e3_r1, list(reversed(e3_r2)))

        fake_runs = [
            {
                "task_id": "E1_lookup", "arm": "NO_PLUGIN", "correct": True, "steps": 2,
                "tool_calls": 1, "tool_errors": 0, "manual_pem_tool_calls": [], "supplied": [],
                "sidecar": {"rerank_calls": 0, "extraction_calls": 0},
                "payload": {"tools_count": 6, "tools_bytes": 4000, "pem_tools_bytes": 0, "hint_chars": 0},
                "timing_ms": {
                    "startup_ms": 400, "pre_step1_ms": 5, "answer_ms": 1000, "turn_stopping_ms": 2,
                    "turn_wall_ms": 1002, "process_wall_ms": 1450, "main_llm_ms": 980,
                    "rerank_llm_ms": 0, "extraction_llm_ms": 0,
                },
                "tokens": {
                    "step1_prompt": 1000, "main_total": 2200, "main_prompt": 2100,
                    "main_cached": 900, "main_completion": 100, "rerank_total": 0,
                    "extraction_total": 0, "all_total": 2200,
                },
            },
            {
                "task_id": "E1_lookup", "arm": "PEM_COLD", "correct": True, "steps": 2,
                "tool_calls": 1, "tool_errors": 0, "manual_pem_tool_calls": [], "supplied": [],
                "sidecar": {"rerank_calls": 0, "extraction_calls": 0},
                "payload": {"tools_count": 13, "tools_bytes": 8000, "pem_tools_bytes": 4000, "hint_chars": 0},
                "timing_ms": {
                    "startup_ms": 500, "pre_step1_ms": 10, "answer_ms": 1100, "turn_stopping_ms": 3,
                    "turn_wall_ms": 1103, "process_wall_ms": 1650, "main_llm_ms": 1050,
                    "rerank_llm_ms": 0, "extraction_llm_ms": 0,
                },
                "tokens": {
                    "step1_prompt": 1800, "main_total": 3800, "main_prompt": 3700,
                    "main_cached": 1700, "main_completion": 100, "rerank_total": 0,
                    "extraction_total": 0, "all_total": 3800,
                },
            },
        ]
        comp = bm.aggregate_results(fake_runs)
        delta = comp["E1_lookup"]["deltas"]["PEM_COLD_vs_NO_PLUGIN"]
        self.assertEqual(delta["all_total_tokens"]["abs"], 1600)
        self.assertEqual(delta["startup_ms"]["abs"], 100)
        md = bm.render_markdown_report({
            "version": "0.7.0", "mode": "unit", "model": "mock", "repeats": 1,
            "status": "completed", "learn_runs": [], "eval_runs": fake_runs,
            "comparison": comp, "recorded_total_tokens": 6000, "recorded_wall_ms": 3100,
        })
        self.assertIn("PEM_COLD_vs_NO_PLUGIN", md)


class TestBenchmarkE2E(unittest.TestCase):
    """Runs the full benchmark against real DSH 0.4.0-rc.1 + local MockOpenAIServer (0 paid calls)."""

    def test_e2e_mock_dsh(self):
        server = MockOpenAIServer()
        provider = {
            "DEEPSEEK_API_KEY": "dummy-secret-key",
            "DEEPSEEK_BASE_URL": server.start(),
            "DEEPSEEK_MODEL": "mock-v4",
        }
        self.addCleanup(server.close)

        def scenario(step, body):
            messages = body["messages"]
            sys_text = "\n".join(bm.extract_text(m.get("content")) for m in messages if m.get("role") in ("system", "developer"))
            last_text = bm.extract_text(messages[-1].get("content"))

            # 1. PEM semantic rerank
            if bm.RERANK_MARKER in sys_text:
                payload = json.loads(last_text)
                q = payload["query"]
                for cand in payload["candidates"]:
                    if ("nova-dispatch" in q or "队列并发" in q) and "配置" in cand["title"]:
                        return {"kind": "text", "text": json.dumps({"selected": cand["id"]})}
                    if ("audit_package" in q or "E_STRICT_ENV" in q or "verified_score" in q) and "校验" in cand["title"]:
                        return {"kind": "text", "text": json.dumps({"selected": cand["id"]})}
                return {"kind": "text", "text": json.dumps({"selected": None})}

            # 2. PEM extraction
            if bm.EXTRACT_MARKER in sys_text:
                payload = json.loads(last_text)
                task = payload["task"]
                tool_ids = [e["id"] for e in payload["evidence"] if e.get("tool")]
                if "atlas-billing" in task:
                    return {"kind": "text", "text": json.dumps({
                        "action": "add", "kind": "method", "title": "多版本服务生效配置核对顺序",
                        "refs": tool_ids,
                        "when": "核对多版本服务生产环境生效配置上限总和时",
                        "unless": ["目录明确标注根目录汇总已含覆写层"],
                        "steps": [
                            "忽略根目录汇总与旧版归档目录",
                            "先读发布变更记录确认当前生效版本号",
                            "合并生效版本基础清单与生产 override 补丁后求和",
                        ],
                        "checks": ["核对覆盖键替换且未覆盖键保留基础值"],
                        "basis": "变更记录指明需合并基础清单与生产补丁",
                    }, ensure_ascii=False)}
                if "verify_release.py" in task:
                    return {"kind": "text", "text": json.dumps({
                        "action": "add", "kind": "method", "title": "严格模式校验脚本调用规范",
                        "refs": tool_ids,
                        "when": "运行校验脚本计算 verified_score 或遇到 E_STRICT_ENV 报错时",
                        "unless": ["脚本不启用严格 schema 门禁"],
                        "steps": [
                            "设置环境变量 AUDIT_SCHEMA=v2",
                            "传入 --mode normalized --format json 参数运行校验脚本",
                        ],
                        "checks": ["确认输出 JSON 中 status 为 ok 并读取 verified_score"],
                        "basis": "裸跑报 E_STRICT_ENV，补充环境变量与参数后成功",
                    }, ensure_ascii=False)}
                return {"kind": "text", "text": json.dumps({"action": "skip", "reason": "one-off"})}

            # 3. Main agent execution (scripted tool behavior; demonstrates proxy + hook fidelity)
            full_text = "\n".join(bm.extract_text(m.get("content")) for m in messages)
            tool_done = sum(1 for m in messages if m.get("role") == "tool")
            has_hint = any(marker in full_text for marker in bm.HINT_MARKERS)

            # L1_learn
            if "atlas-billing" in full_text:
                files_seq = [
                    "services/atlas-billing/CHANGELOG.md",
                    "services/atlas-billing/manifests/v3.json",
                    "services/atlas-billing/overrides/prod_patch.json",
                ]
                if tool_done < len(files_seq):
                    return {"kind": "tool_calls", "calls": [{
                        "name": "read", "id": f"c_{tool_done}",
                        "arguments": {"file_path": files_seq[tool_done]},
                    }]}
                return {"kind": "text", "text": "已按变更记录合并 v3 与生产补丁。\n52"}

            # L2_learn (demonstrates real bash error -> read docs -> recovery!)
            if "verify_release.py" in full_text:
                if tool_done == 0:
                    return {"kind": "tool_calls", "calls": [{
                        "name": "bash", "id": "b_0",
                        "arguments": {"command": f"{sys.executable} verify_release.py bundles/alpha"},
                    }]}
                if tool_done == 1:
                    return {"kind": "tool_calls", "calls": [{
                        "name": "read", "id": "r_1",
                        "arguments": {"file_path": "docs/cli_conventions.md"},
                    }]}
                if tool_done == 2:
                    return {"kind": "tool_calls", "calls": [{
                        "name": "bash", "id": "b_2",
                        "arguments": {
                            "command": f"AUDIT_SCHEMA=v2 {sys.executable} verify_release.py --bundle bundles/alpha --mode normalized --format json",
                        },
                    }]}
                return {"kind": "text", "text": "需设置 AUDIT_SCHEMA=v2 并传入 --mode normalized --format json。\n135"}

            # E1_lookup (single lookup -> should skip extraction under conserve=true)
            if "schedule.txt" in full_text:
                if tool_done == 0:
                    return {"kind": "tool_calls", "calls": [{
                        "name": "read", "id": "r_e1",
                        "arguments": {"file_path": "schedule.txt"},
                    }]}
                return {"kind": "text", "text": "B402"}

            # E2_unrelated (multi-file -> triggers extraction)
            if "差旅明细" in full_text:
                files_seq = ["reimbursement_rule.txt", "q1_travel.csv", "q2_travel.csv"]
                if tool_done < len(files_seq):
                    return {"kind": "tool_calls", "calls": [{
                        "name": "read", "id": f"r_e2_{tool_done}",
                        "arguments": {"file_path": files_seq[tool_done]},
                    }]}
                return {"kind": "text", "text": "2000"}

            # E3_config_audit (with hint skips decoy files; without hint explores decoys first)
            if "nova-dispatch" in full_text:
                files_seq = (
                    [
                        "modules/nova-dispatch/RELEASE_NOTES.md",
                        "modules/nova-dispatch/versions/v4.json",
                        "modules/nova-dispatch/patches/prod_override.json",
                    ]
                    if has_hint else
                    [
                        "overview_summary.txt",
                        "docs/service_notes.md",
                        "modules/nova-dispatch/RELEASE_NOTES.md",
                        "modules/nova-dispatch/versions/v4.json",
                        "modules/nova-dispatch/patches/prod_override.json",
                    ]
                )
                if tool_done < len(files_seq):
                    return {"kind": "tool_calls", "calls": [{
                        "name": "read", "id": f"r_e3_{tool_done}",
                        "arguments": {"file_path": files_seq[tool_done]},
                    }]}
                return {"kind": "text", "text": "132"}

            # E4_cli_pitfall (with hint passes strict flags on first try; without hint hits error first)
            if "audit_package.py" in full_text:
                if has_hint:
                    if tool_done == 0:
                        return {"kind": "tool_calls", "calls": [{
                            "name": "bash", "id": "b_e4_ok",
                            "arguments": {
                                "command": f"AUDIT_SCHEMA=v2 {sys.executable} audit_package.py --target packages/omega --mode normalized --format json",
                            },
                        }]}
                    return {"kind": "text", "text": "284"}
                if tool_done == 0:
                    return {"kind": "tool_calls", "calls": [{
                        "name": "bash", "id": "b_e4_err",
                        "arguments": {"command": f"{sys.executable} audit_package.py packages/omega"},
                    }]}
                if tool_done == 1:
                    return {"kind": "tool_calls", "calls": [{
                        "name": "read", "id": "r_e4_doc",
                        "arguments": {"file_path": "docs/tooling_guide.md"},
                    }]}
                if tool_done == 2:
                    return {"kind": "tool_calls", "calls": [{
                        "name": "bash", "id": "b_e4_retry",
                        "arguments": {
                            "command": f"AUDIT_SCHEMA=v2 {sys.executable} audit_package.py --target packages/omega --mode normalized --format json",
                        },
                    }]}
                return {"kind": "text", "text": "284"}

            return {"kind": "text", "text": "unexpected"}

        server.set_scenario(scenario)
        report = bm.execute(provider, "mock", repeats=1, include_pem_off=True)
        self.assertEqual(report["status"], "completed")
        self.assertEqual(report["frozen_active_items"], 2)

        # Verify all tasks graded correctly
        for r in report["learn_runs"] + report["eval_runs"]:
            self.assertTrue(r["correct"], f"Failed grading: {r['run_id']} -> {r['answer_preview']}")

        by_key = {(r["task_id"], r["arm"]): r for r in report["eval_runs"]}

        # 1. Verify NO_PLUGIN has 0 PEM tools, while PEM_* arms have 7 PEM tools!
        self.assertEqual(by_key[("E1_lookup", "NO_PLUGIN")]["payload"]["pem_tools_count"], 0)
        self.assertEqual(by_key[("E1_lookup", "NO_PLUGIN")]["payload"]["pem_tools_bytes"], 0)
        for arm in ("PEM_OFF", "PEM_COLD", "PEM_WARM"):
            self.assertEqual(by_key[("E1_lookup", arm)]["payload"]["pem_tools_count"], 7)
            self.assertGreater(by_key[("E1_lookup", arm)]["payload"]["pem_tools_bytes"], 1000)

        # 2. Verify E1_lookup skips extraction under conserve=true
        self.assertEqual(by_key[("E1_lookup", "PEM_COLD")]["sidecar"]["extraction_calls"], 0)
        self.assertIn("single_lookup", by_key[("E1_lookup", "PEM_COLD")]["signals"])
        self.assertEqual(by_key[("E1_lookup", "PEM_WARM")]["supplied"], [])

        # 3. Verify E2_unrelated triggers extraction in PEM_COLD / PEM_WARM and NOT in NO_PLUGIN / PEM_OFF
        self.assertEqual(by_key[("E2_unrelated", "NO_PLUGIN")]["sidecar"]["extraction_calls"], 0)
        self.assertEqual(by_key[("E2_unrelated", "PEM_OFF")]["sidecar"]["extraction_calls"], 0)
        self.assertEqual(by_key[("E2_unrelated", "PEM_COLD")]["sidecar"]["extraction_calls"], 1)
        self.assertEqual(by_key[("E2_unrelated", "PEM_WARM")]["supplied"], [])

        # 4. Verify transfer tasks received hints and used fewer steps in PEM_WARM vs NO_PLUGIN
        for tid in ("E3_config_audit", "E4_cli_pitfall"):
            self.assertEqual(len(by_key[(tid, "PEM_WARM")]["supplied"]), 1)
            self.assertEqual(by_key[(tid, "NO_PLUGIN")]["supplied"], [])
            self.assertLess(by_key[(tid, "PEM_WARM")]["steps"], by_key[(tid, "NO_PLUGIN")]["steps"])
        self.assertGreaterEqual(by_key[("E4_cli_pitfall", "NO_PLUGIN")]["tool_errors"], 1)
        self.assertEqual(by_key[("E4_cli_pitfall", "PEM_WARM")]["tool_errors"], 0)


if __name__ == "__main__":
    unittest.main()
