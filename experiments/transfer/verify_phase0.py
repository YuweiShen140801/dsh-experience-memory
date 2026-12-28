"""E3-04 AppWorld 完整任务迁移

Phase 0 end-to-end verification for isolated DSH headless + PEM v0.4.2.

Runs 5 automated checks against the real `dsh headless` CLI and unmodified PEM
v0.4.2 bundle using a local deterministic Mock OpenAI HTTP server on 127.0.0.1:
  1. Arm A (no PEM): 0 `experience_*` tools exposed; clean session audit.
  2. Arm P (ws1): all 7 `experience_*` tools exposed; `ping`, `search` (only
     returns `probation`, hides `candidate`), `get`, `record`, and observes
     real `review` behavior under `--approval-policy never`.
  3. Arm P (ws2): cross-workspace isolation (`search`, `list`, `get` with ws1 ID).
  4. Arm P (ws3 unregistered): fail-closed workspace check without fallback.
  5. Arm P (ws1 restart): cross-process persistence verified in a fresh process.

Zero external network requests, zero paid LLM calls, zero access to `~/.dsh`.
"""

from __future__ import annotations

from datetime import datetime, timezone
import http.server
import json
from pathlib import Path
import socketserver
import sys
import threading
import time

from experiments.common import harness as h

REPORTS_DIR = h.BASE / "reports/transfer"
RUNS_DIR = h.BASE / "runs/appworld"


def _extract_last_tool_json(messages: list[dict], tool_call_id: str) -> dict | None:
    for msg in reversed(messages):
        if msg.get("role") == "tool" and msg.get("tool_call_id") == tool_call_id:
            content = msg.get("content")
            if isinstance(content, list):
                text = "\n".join(
                    p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text"
                )
            else:
                text = str(content or "")
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return {"_raw": text}
    return None


class MockOpenAIServer:
    """Deterministic OpenAI Chat Completions server (streaming + non-streaming)."""

    def __init__(self) -> None:
        self.scenario = None
        self.requests: list[dict] = []
        self._step = 0
        self._lock = threading.Lock()
        self._httpd = _ReusableTCPServer(("127.0.0.1", 0), self._make_handler())
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def start(self) -> str:
        self._thread.start()
        return f"http://127.0.0.1:{self.port}/v1"

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def set_scenario(self, fn) -> None:
        with self._lock:
            self.scenario = fn
            self.requests = []
            self._step = 0

    def _make_handler(self):
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                with parent._lock:
                    parent._step += 1
                    step = parent._step
                    parent.requests.append(body)
                    fn = parent.scenario
                decision = fn(step, body)
                stream = bool(body.get("stream"))
                usage = {"prompt_tokens": 120 + step * 10, "completion_tokens": 25, "total_tokens": 145 + step * 10}
                model = body.get("model", "phase0-mock")
                cid = f"chatcmpl-phase0-{step}"

                if not stream:
                    if decision["kind"] == "tool_calls":
                        msg = {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": tc["id"],
                                    "type": "function",
                                    "function": {
                                        "name": tc["name"],
                                        "arguments": json.dumps(tc["arguments"], ensure_ascii=False),
                                    },
                                }
                                for tc in decision["calls"]
                            ],
                        }
                        finish = "tool_calls"
                    else:
                        msg = {"role": "assistant", "content": decision["text"]}
                        finish = "stop"
                    payload = json.dumps(
                        {
                            "id": cid,
                            "object": "chat.completion",
                            "created": 1700000000,
                            "model": model,
                            "choices": [{"index": 0, "message": msg, "finish_reason": finish}],
                            "usage": usage,
                        },
                        ensure_ascii=False,
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return

                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()

                def send_chunk(obj: dict) -> None:
                    data = f"data: {json.dumps(obj, ensure_ascii=False)}\n\n".encode("utf-8")
                    self.wfile.write(data)
                    self.wfile.flush()

                base = {"id": cid, "object": "chat.completion.chunk", "created": 1700000000, "model": model}
                if decision["kind"] == "tool_calls":
                    tc_deltas = [
                        {
                            "index": idx,
                            "id": tc["id"],
                            "type": "function",
                            "function": {
                                "name": tc["name"],
                                "arguments": json.dumps(tc["arguments"], ensure_ascii=False),
                            },
                        }
                        for idx, tc in enumerate(decision["calls"])
                    ]
                    send_chunk({**base, "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": tc_deltas}, "finish_reason": None}]})
                    send_chunk({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
                else:
                    send_chunk({**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": decision["text"]}, "finish_reason": None}]})
                    send_chunk({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})

                send_chunk({**base, "choices": [], "usage": usage})
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        return Handler


class _ReusableTCPServer(socketserver.TCPServer):
    allow_reuse_address = True


def _check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def _wire_pem_tools(requests: list[dict]) -> list[str]:
    if not requests:
        return []
    names = [t.get("function", {}).get("name", "") for t in requests[0].get("tools", [])]
    return sorted(n for n in names if n.startswith("experience_"))


def run_phase0() -> dict:
    started = time.monotonic()
    run_id = datetime.now(timezone.utc).strftime("phase0-%Y%m%dT%H%M%S%fZ")
    run_dir = RUNS_DIR / run_id
    dsh_a = run_dir / "dsh-home-A"
    dsh_p = run_dir / "dsh-home-P"
    ws_a = run_dir / "workspaces" / "ws_a"
    ws1 = run_dir / "workspaces" / "ws1"
    ws2 = run_dir / "workspaces" / "ws2"
    ws3_unreg = run_dir / "workspaces" / "ws3_unregistered"
    for p in (ws_a, ws1, ws2, ws3_unreg):
        p.mkdir(parents=True, exist_ok=True)

    # 1. Initialize isolated DSH homes (A without PEM, P with unmodified PEM v0.4.2)
    h.init_isolated_dsh_home(dsh_a, enable_pem=False, disable_retry=True)
    h.init_isolated_dsh_home(dsh_p, enable_pem=True, disable_retry=True)

    # 2. Register workspaces via DSH's real workspaceRegistry (ws3 intentionally omitted!)
    ws_map_a = h.register_workspaces(dsh_a, [ws_a])
    ws_map_p = h.register_workspaces(dsh_p, [ws1, ws2])

    # 3. Seed ws1 with 2 probation items (target + distractor) and 1 candidate (must stay hidden)
    seeded = h.seed_experiences(
        dsh_p,
        ws1,
        [
            {
                "kind": "workflow",
                "state": "probation",
                "title": "分页导出 Bug 时复用首次响应",
                "when": "分页查询全部 Bug 并导出 CSV 且数据稳定时",
                "preconditions": ["接口为只读位置分页"],
                "unless": ["要求强制刷新或接口改用游标分页"],
                "content": ["首次查询起保存每页原始 JSON", "导出与核验复用本地文件避免重复请求"],
                "expectedEffect": "减少取全后重复查页并保持数据一致",
                "checks": ["核对导出总条数与唯一 ID"],
            },
            {
                "kind": "pitfall",
                "state": "probation",
                "title": "前端样式变量命名避免硬编码色值",
                "when": "修改 Svelte 组件主题背景色时",
                "preconditions": ["存在集中式主题变量表"],
                "unless": ["独立静态邮件模板无主题系统"],
                "content": ["优先引用语义主题 token 而非十六进制硬编码"],
                "expectedEffect": "保持暗色与亮色主题一致",
                "checks": ["切换主题核对对比度"],
            },
            {
                "kind": "strategy",
                "state": "candidate",
                "title": "未审核候选分页策略不应被搜到",
                "when": "分页查询全部 Bug 并导出 CSV 时",
                "preconditions": ["仅用于测试 candidate 不可检索"],
                "unless": ["任何正式检索都不应返回 candidate"],
                "content": ["此条处于 candidate 状态，experience_search 不得返回"],
                "expectedEffect": "验证状态隔离",
                "checks": ["确认搜索结果中不含此条目"],
            },
        ],
    )
    target_item_id = seeded["items"][0]["itemId"]
    candidate_item_id = seeded["items"][2]["itemId"]

    mock = MockOpenAIServer()
    base_url = mock.start()
    results: dict[str, dict] = {}
    recorded_new_id: dict[str, str | None] = {"value": None}

    try:
        # --- Test 1: Arm A (no PEM) ---
        mock.set_scenario(lambda step, body: {"kind": "text", "text": "ARM_A_OK"})
        out_a = h.run_headless_task(
            dsh_a,
            ws_a,
            "Phase 0 check: Arm A without PEM",
            base_url=base_url,
            api_key="phase0-mock-key",
            model="phase0-mock",
        )
        sid_a = out_a["stream"]["session_id"]
        _check(out_a["returncode"] == 0 and sid_a, f"Arm A failed: {out_a}")
        audit_a = h.audit_session(dsh_a, sid_a)
        wire_a = _wire_pem_tools(mock.requests)
        _check(wire_a == [], f"Arm A unexpectedly exposed PEM tools on wire: {wire_a}")
        _check(audit_a["pem_tools_exposed"] == [], f"Arm A session logged PEM tools: {audit_a['pem_tools_exposed']}")
        _check(audit_a["completed"] and not audit_a["has_session_title_llm"], f"Arm A audit check failed: {audit_a}")
        results["arm_a_no_pem"] = {
            "passed": True,
            "session_id": sid_a,
            "wire_pem_tools": wire_a,
            "audit_pem_tools": audit_a["pem_tools_exposed"],
            "steps": audit_a["steps"],
            "usage": audit_a["usage"],
            "elapsed_ms": out_a["elapsed_ms"],
        }

        # --- Test 2: Arm P ws1 (ping, search, get, record, review under never) ---
        def scenario_p_ws1(step: int, body: dict) -> dict:
            msgs = body.get("messages", [])
            if step == 1:
                return {
                    "kind": "tool_calls",
                    "calls": [
                        {"id": "p1_ping", "name": "experience_ping", "arguments": {}},
                        {"id": "p1_search", "name": "experience_search", "arguments": {"query": "分页查询 Bug 导出 CSV"}},
                    ],
                }
            if step == 2:
                search_res = _extract_last_tool_json(msgs, "p1_search") or {}
                top_id = (search_res.get("results") or [{}])[0].get("itemId", target_item_id)
                return {
                    "kind": "tool_calls",
                    "calls": [
                        {"id": "p2_get", "name": "experience_get", "arguments": {"itemId": top_id}},
                        {
                            "id": "p2_record",
                            "name": "experience_record",
                            "arguments": {
                                "kind": "workflow",
                                "title": "Phase0 运行期写入候选",
                                "when": "headless 端到端写入持久化验证",
                                "content": ["调用 experience_record 写入 candidate"],
                                "expectedEffect": "重启后可在 experience_list 中读回",
                            },
                        },
                    ],
                }
            if step == 3:
                rec_res = _extract_last_tool_json(msgs, "p2_record") or {}
                new_id = rec_res.get("itemId")
                recorded_new_id["value"] = new_id
                return {
                    "kind": "tool_calls",
                    "calls": [
                        {
                            "id": "p3_review",
                            "name": "experience_review",
                            "arguments": {
                                "itemId": new_id or target_item_id,
                                "action": "accept",
                                "reason": "Phase0 check headless approval-policy never behavior",
                            },
                        }
                    ],
                }
            return {"kind": "text", "text": "ARM_P_WS1_OK"}

        mock.set_scenario(scenario_p_ws1)
        out_p1 = h.run_headless_task(
            dsh_p,
            ws1,
            "Phase 0 check: Arm P ws1 tools",
            base_url=base_url,
            api_key="phase0-mock-key",
            model="phase0-mock",
        )
        sid_p1 = out_p1["stream"]["session_id"]
        _check(out_p1["returncode"] == 0 and sid_p1, f"Arm P ws1 failed: {out_p1}")
        audit_p1 = h.audit_session(dsh_p, sid_p1)
        wire_p1 = _wire_pem_tools(mock.requests)
        expected_tools = [
            "experience_delete",
            "experience_get",
            "experience_list",
            "experience_ping",
            "experience_record",
            "experience_review",
            "experience_search",
        ]
        _check(wire_p1 == expected_tools, f"Expected 7 PEM tools on wire, got {wire_p1}")
        _check(audit_p1["pem_tools_exposed"] == expected_tools, f"Audit PEM tools mismatch: {audit_p1['pem_tools_exposed']}")

        by_tool = {c["tool"]: c for c in audit_p1["pem_calls"]}
        ping_obj = json.loads(by_tool["experience_ping"]["result_text"])
        search_obj = json.loads(by_tool["experience_search"]["result_text"])
        get_obj = json.loads(by_tool["experience_get"]["result_text"])
        rec_obj = json.loads(by_tool["experience_record"]["result_text"])
        rev_call = by_tool["experience_review"]

        _check(ping_obj == {"status": "ok", "plugin": "PEM", "version": "0.4.2"}, f"Bad ping: {ping_obj}")
        returned_ids = [r["itemId"] for r in search_obj.get("results", [])]
        _check(target_item_id in returned_ids and returned_ids[0] == target_item_id, f"Target not ranked #1: {search_obj}")
        _check(candidate_item_id not in returned_ids, f"Candidate leaked into search: {search_obj}")
        _check(bool(search_obj["results"][0].get("unless")), "Missing unless in search result")
        _check(get_obj.get("found") is True and get_obj["item"]["itemId"] == target_item_id, f"Bad get: {get_obj}")
        _check(rec_obj.get("success") is True and rec_obj.get("state") == "candidate", f"Bad record: {rec_obj}")
        _check(
            rev_call["is_error"] is True and "approval" in (rev_call["result_text"] or "").lower(),
            f"Expected experience_review to fail closed under --approval-policy never, got: {rev_call}",
        )
        results["arm_p_ws1_tools"] = {
            "passed": True,
            "session_id": sid_p1,
            "wire_pem_tools": wire_p1,
            "ping": ping_obj,
            "search_count": search_obj["count"],
            "search_top_id": returned_ids[0],
            "candidate_hidden": candidate_item_id not in returned_ids,
            "get_found": get_obj["found"],
            "record_item_id": rec_obj["itemId"],
            "review_under_approval_never": {
                "is_error": rev_call["is_error"],
                "result_text": rev_call["result_text"],
            },
            "steps": audit_p1["steps"],
            "usage": audit_p1["usage"],
            "elapsed_ms": out_p1["elapsed_ms"],
        }

        # --- Test 3: Arm P ws2 (cross-workspace isolation) ---
        def scenario_p_ws2(step: int, body: dict) -> dict:
            if step == 1:
                return {
                    "kind": "tool_calls",
                    "calls": [
                        {"id": "w2_search", "name": "experience_search", "arguments": {"query": "分页查询 Bug 导出 CSV"}},
                        {"id": "w2_list", "name": "experience_list", "arguments": {}},
                        {"id": "w2_get_foreign", "name": "experience_get", "arguments": {"itemId": target_item_id}},
                    ],
                }
            return {"kind": "text", "text": "ARM_P_WS2_OK"}

        mock.set_scenario(scenario_p_ws2)
        out_p2 = h.run_headless_task(
            dsh_p,
            ws2,
            "Phase 0 check: Arm P ws2 cross-workspace isolation",
            base_url=base_url,
            api_key="phase0-mock-key",
            model="phase0-mock",
        )
        sid_p2 = out_p2["stream"]["session_id"]
        _check(out_p2["returncode"] == 0 and sid_p2, f"Arm P ws2 failed: {out_p2}")
        audit_p2 = h.audit_session(dsh_p, sid_p2)
        by_tool2 = {c["tool"]: c for c in audit_p2["pem_calls"]}
        s2 = json.loads(by_tool2["experience_search"]["result_text"])
        l2 = json.loads(by_tool2["experience_list"]["result_text"])
        g2 = json.loads(by_tool2["experience_get"]["result_text"])
        _check(s2 == {"count": 0, "results": []}, f"ws2 leaked search results: {s2}")
        _check(l2 == {"total": 0, "results": []}, f"ws2 leaked list results: {l2}")
        _check(g2 == {"found": False}, f"ws2 leaked foreign item via get: {g2}")
        results["arm_p_ws2_isolation"] = {
            "passed": True,
            "session_id": sid_p2,
            "search_count": s2["count"],
            "list_total": l2["total"],
            "foreign_get_found": g2["found"],
            "elapsed_ms": out_p2["elapsed_ms"],
        }

        # --- Test 4: Arm P ws3 unregistered (fail-closed) ---
        def scenario_p_ws3(step: int, body: dict) -> dict:
            if step == 1:
                return {
                    "kind": "tool_calls",
                    "calls": [
                        {"id": "w3_search", "name": "experience_search", "arguments": {"query": "分页查询"}},
                        {"id": "w3_get", "name": "experience_get", "arguments": {"itemId": target_item_id}},
                    ],
                }
            return {"kind": "text", "text": "ARM_P_WS3_OK"}

        mock.set_scenario(scenario_p_ws3)
        out_p3 = h.run_headless_task(
            dsh_p,
            ws3_unreg,
            "Phase 0 check: unregistered dir fail-closed",
            base_url=base_url,
            api_key="phase0-mock-key",
            model="phase0-mock",
        )
        sid_p3 = out_p3["stream"]["session_id"]
        _check(out_p3["returncode"] == 0 and sid_p3, f"Arm P ws3 failed: {out_p3}")
        audit_p3 = h.audit_session(dsh_p, sid_p3)
        by_tool3 = {c["tool"]: c for c in audit_p3["pem_calls"]}
        s3 = by_tool3["experience_search"]
        g3 = json.loads(by_tool3["experience_get"]["result_text"])
        _check(s3["is_error"] is True and "workspace" in (s3["result_text"] or "").lower(), f"Unregistered search did not fail closed: {s3}")
        _check(g3 == {"found": False}, f"Unregistered get leaked item: {g3}")
        results["arm_p_unregistered_fail_closed"] = {
            "passed": True,
            "session_id": sid_p3,
            "search_error": s3["result_text"],
            "foreign_get_found": g3["found"],
            "elapsed_ms": out_p3["elapsed_ms"],
        }

        # --- Test 5: Arm P ws1 fresh process persistence check ---
        def scenario_p_restart(step: int, body: dict) -> dict:
            if step == 1:
                return {
                    "kind": "tool_calls",
                    "calls": [{"id": "w1_list_restart", "name": "experience_list", "arguments": {}}],
                }
            return {"kind": "text", "text": "ARM_P_RESTART_OK"}

        mock.set_scenario(scenario_p_restart)
        out_p4 = h.run_headless_task(
            dsh_p,
            ws1,
            "Phase 0 check: persistence across headless restart",
            base_url=base_url,
            api_key="phase0-mock-key",
            model="phase0-mock",
        )
        sid_p4 = out_p4["stream"]["session_id"]
        _check(out_p4["returncode"] == 0 and sid_p4, f"Arm P restart failed: {out_p4}")
        audit_p4 = h.audit_session(dsh_p, sid_p4)
        l4 = json.loads(audit_p4["pem_calls"][0]["result_text"])
        listed_ids = {r["itemId"] for r in l4["results"]}
        _check(l4["total"] == 4, f"Expected 4 persisted items (3 seeded + 1 recorded), got {l4['total']}")
        _check(target_item_id in listed_ids and recorded_new_id["value"] in listed_ids, "Persisted IDs missing after restart")
        results["arm_p_ws1_persistence_restart"] = {
            "passed": True,
            "session_id": sid_p4,
            "persisted_total": l4["total"],
            "contains_seeded_and_recorded": True,
            "elapsed_ms": out_p4["elapsed_ms"],
        }
    finally:
        mock.close()

    summary = {
        "status": "passed",
        "run_id": run_id,
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "paid_model_calls": 0,
        "real_llm_tokens": 0,
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "isolated_dsh_homes": {"A": str(dsh_a), "P": str(dsh_p)},
        "workspaces_A": ws_map_a,
        "workspaces_P": ws_map_p,
        "tests": results,
    }
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    report_path = REPORTS_DIR / "phase0-summary.json"
    report_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary


if __name__ == "__main__":
    try:
        out = run_phase0()
    except Exception as exc:
        print(f"PHASE0_FAILED: {exc}", file=sys.stderr)
        raise
    print(json.dumps(out, ensure_ascii=False, indent=2))
