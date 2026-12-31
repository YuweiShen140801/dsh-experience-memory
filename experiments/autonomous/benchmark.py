"""Benchmark comparing DSH main-agent latency, tokens, and accuracy with vs without PEM v0.7.0.

Measures:
- True NO_PLUGIN baseline (PEM not installed: 0 PEM tools, 0 hooks, 0 storage)
- PEM_COLD (PEM v0.7.0 default config, empty memory DB)
- PEM_WARM (PEM v0.7.0 default config, memory frozen from temporally isolated learning tasks)
- Optional PEM_OFF (PEM installed with autoExtract/autoRecall/errorRecall off: isolates static tax)

All HTTP traffic passes through a local transparent streaming MeteringProxy so main-agent,
pem-rerank, and pem-extraction calls are separated with exact latency, payload bytes, and tokens.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import http.client
import http.server
import json
from pathlib import Path
import re
import shutil
import socketserver
import statistics
import subprocess
import threading
import time
from urllib.parse import urlparse

try:
    from compression import zstd
except ImportError:
    import zstandard as zstd

from . import native_pilot as native, runtime

ARMS_OVERHEAD = ("NO_PLUGIN", "PEM_COLD", "PEM_WARM")
ARMS_TRANSFER = ("NO_PLUGIN", "PEM_WARM")

RERANK_MARKER = "你是经验适用性筛选器"
EXTRACT_MARKER = "判断给定历史轨迹是否包含能改变未来同类型任务行动的程序经验"
HINT_MARKERS = ("[PEM参考｜", "[PEM报错避坑参考｜")


def save_json(path: Path, obj) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")
    tmp.replace(path)


def extract_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    return ""


def parse_usage(raw: dict | None) -> dict:
    """Normalize OpenAI / DeepSeek usage fields without dropping cache or reasoning splits."""
    if not isinstance(raw, dict) or not raw:
        return {}
    prompt = raw.get("prompt_tokens")
    completion = raw.get("completion_tokens")
    total = raw.get("total_tokens")
    p_details = raw.get("prompt_tokens_details") or {}
    c_details = raw.get("completion_tokens_details") or {}

    cached = p_details.get("cached_tokens")
    if cached is None:
        cached = raw.get("prompt_cache_hit_tokens")
    if cached is None:
        cached = raw.get("cache_read_input_tokens")

    reasoning = c_details.get("reasoning_tokens")
    if reasoning is None:
        reasoning = raw.get("reasoning_tokens")

    uncached = None
    if isinstance(prompt, int) and isinstance(cached, int):
        uncached = max(0, prompt - cached)
    elif isinstance(raw.get("prompt_cache_miss_tokens"), int):
        uncached = raw["prompt_cache_miss_tokens"]

    out = {}
    if isinstance(prompt, int):
        out["prompt_tokens"] = prompt
    if isinstance(cached, int):
        out["cached_tokens"] = cached
    if isinstance(uncached, int):
        out["uncached_prompt_tokens"] = uncached
    if isinstance(completion, int):
        out["completion_tokens"] = completion
    if isinstance(reasoning, int):
        out["reasoning_tokens"] = reasoning
    if isinstance(total, int):
        out["total_tokens"] = total
    return out


def classify_request(body: dict) -> dict:
    """Classify an OpenAI Chat Completions request into main_agent / pem_rerank / pem_extraction."""
    messages = body.get("messages") or []
    sys_text = ""
    for m in messages:
        if m.get("role") in ("system", "developer"):
            sys_text += extract_text(m.get("content")) + "\n"
    last_text = extract_text(messages[-1].get("content")) if messages else ""

    tools = body.get("tools") or []
    tools_bytes = len(json.dumps(tools, ensure_ascii=False).encode("utf-8")) if tools else 0
    pem_tools = []
    for t in tools:
        fn = t.get("function") if isinstance(t, dict) else None
        name = fn.get("name", "") if isinstance(fn, dict) else str(t.get("name", ""))
        if name.startswith("experience_"):
            pem_tools.append(t)
    pem_tools_bytes = len(json.dumps(pem_tools, ensure_ascii=False).encode("utf-8")) if pem_tools else 0
    pem_tool_names = [
        (t.get("function") or {}).get("name", t.get("name", ""))
        for t in pem_tools
    ]

    info = {
        "role": "main_agent",
        "sub_kind": "step",
        "tools_count": len(tools),
        "tools_bytes": tools_bytes,
        "pem_tools_count": len(pem_tools),
        "pem_tools_bytes": pem_tools_bytes,
        "pem_tool_names": pem_tool_names,
        "messages_count": len(messages),
        "messages_bytes": len(json.dumps(messages, ensure_ascii=False).encode("utf-8")),
        "has_pem_hint": False,
        "pem_hint_timing": None,
        "pem_hint_chars": 0,
    }

    if RERANK_MARKER in sys_text:
        info["role"] = "pem_rerank"
        try:
            payload = json.loads(last_text)
            info["sub_kind"] = payload.get("timing", "unknown")
            info["candidate_count"] = len(payload.get("candidates") or [])
        except ValueError:
            info["sub_kind"] = "unknown"
        return info

    if EXTRACT_MARKER in sys_text:
        info["role"] = "pem_extraction"
        try:
            payload = json.loads(last_text)
            info["sub_kind"] = payload.get("route", "unknown")
            info["existing_count"] = len(payload.get("existing") or [])
            info["evidence_count"] = len(payload.get("evidence") or [])
        except ValueError:
            info["sub_kind"] = "unknown"
        return info

    for m in messages:
        if m.get("role") != "user":
            continue
        txt = extract_text(m.get("content"))
        if any(marker in txt for marker in HINT_MARKERS):
            info["has_pem_hint"] = True
            info["pem_hint_timing"] = "on_error" if "[PEM报错避坑参考｜" in txt else "pre_task"
            info["pem_hint_chars"] += len(txt)
    return info


def parse_sidecar_decision(role: str, content_text: str) -> dict | None:
    if role not in ("pem_rerank", "pem_extraction") or not content_text:
        return None
    cleaned = content_text.strip()
    m = re.match(r"^```(?:json)?\s*([\s\S]*?)\s*```$", cleaned, re.IGNORECASE)
    if m:
        cleaned = m.group(1)
    try:
        parsed = json.loads(cleaned)
    except ValueError:
        return {"parse_error": True}
    if not isinstance(parsed, dict):
        return {"parse_error": True}
    if role == "pem_rerank":
        return {"selected": parsed.get("selected")}
    return {
        "action": parsed.get("action"),
        "kind": parsed.get("kind"),
        "reason": parsed.get("reason"),
    }


def _extract_sse_metadata(raw_bytes: bytes) -> tuple[dict, str | None, str]:
    """Extract usage, finish_reason, and assembled text from an OpenAI SSE byte stream."""
    usage = {}
    finish = None
    chunks = []
    for line in raw_bytes.decode("utf-8", errors="replace").splitlines():
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            obj = json.loads(payload)
        except ValueError:
            continue
        if obj.get("usage"):
            usage = parse_usage(obj["usage"])
        for choice in obj.get("choices") or []:
            if choice.get("finish_reason"):
                finish = choice["finish_reason"]
            delta = choice.get("delta") or {}
            if isinstance(delta.get("content"), str):
                chunks.append(delta["content"])
    return usage, finish, "".join(chunks)


def _extract_json_metadata(raw_bytes: bytes) -> tuple[dict, str | None, str]:
    try:
        obj = json.loads(raw_bytes.decode("utf-8", errors="replace"))
    except ValueError:
        return {}, None, ""
    usage = parse_usage(obj.get("usage"))
    finish = None
    text = ""
    choices = obj.get("choices") or []
    if choices:
        finish = choices[0].get("finish_reason")
        msg = choices[0].get("message") or {}
        text = extract_text(msg.get("content"))
    return usage, finish, text


class _ThreadingTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class MeteringProxy:
    """Transparent streaming OpenAI proxy that meters every main & PEM LLM call."""

    def __init__(self, upstream_base_url: str, timeout: float = 180.0, *, max_requests=None) -> None:
        self.max_requests = max_requests
        self.forwarded = 0
        self.limit_hit = False
        parsed = urlparse(upstream_base_url.rstrip("/"))
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError(f"Unsupported upstream URL: {upstream_base_url}")
        self.scheme = parsed.scheme
        self.host = parsed.hostname
        self.port_upstream = parsed.port or (443 if parsed.scheme == "https" else 80)
        self.base_path = parsed.path.rstrip("/")
        self.timeout = timeout
        self._lock = threading.Lock()
        self._t0 = time.monotonic()
        self.calls: list[dict] = []
        self._httpd = _ThreadingTCPServer(("127.0.0.1", 0), self._make_handler())
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def start(self) -> str:
        self._thread.start()
        return f"http://127.0.0.1:{self.port}{self.base_path or '/v1'}"

    def reset(self, t0: float | None = None) -> None:
        with self._lock:
            self.calls = []
            self._t0 = time.monotonic() if t0 is None else t0

    def snapshot(self) -> list[dict]:
        with self._lock:
            return [dict(c) for c in self.calls]

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def _make_handler(self):
        proxy = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _upstream_path(self) -> str:
                # Preserve the exact path requested by DSH (which already starts with base_path or /v1).
                if proxy.base_path and not self.path.startswith(proxy.base_path):
                    return proxy.base_path + self.path
                return self.path

            def do_POST(self):
                t_req = time.monotonic()
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length) if length > 0 else b""
                try:
                    parsed_body = json.loads(raw_body.decode("utf-8"))
                except ValueError:
                    parsed_body = {}
                meta = classify_request(parsed_body) if isinstance(parsed_body, dict) else {"role": "unknown"}

                with proxy._lock:
                    if proxy.max_requests is not None and proxy.forwarded >= proxy.max_requests:
                        proxy.limit_hit = True
                        self.send_error(403, "Experiment request limit reached")
                        return
                    proxy.forwarded += 1

                fwd_headers = {}
                for k, v in self.headers.items():
                    kl = k.lower()
                    if kl in ("host", "connection", "proxy-connection", "content-length", "accept-encoding"):
                        continue
                    fwd_headers[k] = v
                fwd_headers["Content-Length"] = str(len(raw_body))
                fwd_headers["Accept-Encoding"] = "identity"
                fwd_headers["Connection"] = "close"

                conn_cls = http.client.HTTPSConnection if proxy.scheme == "https" else http.client.HTTPConnection
                conn = conn_cls(proxy.host, proxy.port_upstream, timeout=proxy.timeout)
                status = 0
                ttfb_ms = None
                resp_chunks: list[bytes] = []
                err_name = None
                content_type = ""
                try:
                    conn.request("POST", self._upstream_path(), body=raw_body, headers=fwd_headers)
                    resp = conn.getresponse()
                    status = resp.status
                    content_type = resp.getheader("Content-Type", "")
                    is_stream = "text/event-stream" in content_type.lower() or bool(parsed_body.get("stream"))

                    self.send_response(status, resp.reason)
                    for hk, hv in resp.getheaders():
                        hkl = hk.lower()
                        if hkl in ("transfer-encoding", "connection", "keep-alive", "content-length"):
                            continue
                        self.send_header(hk, hv)
                    if is_stream:
                        self.send_header("Transfer-Encoding", "chunked")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        while True:
                            chunk = resp.read1(8192) if hasattr(resp, "read1") else resp.read(4096)
                            if not chunk:
                                break
                            if ttfb_ms is None:
                                ttfb_ms = round((time.monotonic() - t_req) * 1000, 1)
                            resp_chunks.append(chunk)
                            self.wfile.write(f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n")
                            self.wfile.flush()
                        self.wfile.write(b"0\r\n\r\n")
                        self.wfile.flush()
                    else:
                        data = resp.read()
                        ttfb_ms = round((time.monotonic() - t_req) * 1000, 1)
                        resp_chunks.append(data)
                        self.send_header("Content-Length", str(len(data)))
                        self.send_header("Connection", "close")
                        self.end_headers()
                        self.wfile.write(data)
                        self.wfile.flush()
                except BaseException as exc:
                    err_name = f"{type(exc).__name__}: {exc}"
                    try:
                        msg = json.dumps({"error": {"message": err_name}}).encode("utf-8")
                        self.send_response(502)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(msg)))
                        self.send_header("Connection", "close")
                        self.end_headers()
                        self.wfile.write(msg)
                    except OSError:
                        pass
                finally:
                    try:
                        conn.close()
                    except OSError:
                        pass
                    self.close_connection = True
                    t_end = time.monotonic()
                    joined = b"".join(resp_chunks)
                    if "text/event-stream" in content_type.lower() or joined.startswith(b"data:"):
                        usage, finish, text = _extract_sse_metadata(joined)
                    else:
                        usage, finish, text = _extract_json_metadata(joined)
                    record = {
                        **meta,
                        "request_bytes": len(raw_body),
                        "response_bytes": len(joined),
                        "http_status": status,
                        "finish_reason": finish,
                        "error": err_name,
                        "started_offset_ms": round((t_req - proxy._t0) * 1000, 1),
                        "ended_offset_ms": round((t_end - proxy._t0) * 1000, 1),
                        "ttfb_ms": ttfb_ms,
                        "http_ms": round((t_end - t_req) * 1000, 1),
                        "usage": usage,
                    }
                    decision = parse_sidecar_decision(meta.get("role", ""), text)
                    if decision is not None:
                        record["decision"] = decision
                    with proxy._lock:
                        proxy.calls.append(record)

        return Handler


# ---------------------------------------------------------------------------
# Benchmark fixtures (2 Learning + 4 Evaluation tasks)
# ---------------------------------------------------------------------------

def _cli_validator_script(bundle_label: str) -> str:
    """Self-contained zero-network Python CLI with a realistic strict-mode convention."""
    return f'''#!/usr/bin/env python3
"""Workspace {bundle_label} integrity validator."""
import argparse
import json
import os
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description="Validate a release/package bundle")
    parser.add_argument("target_pos", nargs="?")
    parser.add_argument("--bundle", dest="target_opt")
    parser.add_argument("--package", dest="target_opt2")
    parser.add_argument("--target", dest="target_opt3")
    parser.add_argument("--mode", default="raw")
    parser.add_argument("--format", default="text")
    args = parser.parse_args()

    target = args.target_opt or args.target_opt2 or args.target_opt3 or args.target_pos
    if not target:
        sys.stderr.write("ERROR[E_NO_TARGET]: target directory is required.\\n")
        sys.exit(2)

    if os.environ.get("AUDIT_SCHEMA") != "v2" or args.mode != "normalized" or args.format != "json":
        sys.stderr.write(
            "ERROR[E_STRICT_ENV]: raw invocation rejected under strict schema gate. "
            "Consult workspace CLI conventions before retrying.\\n"
        )
        sys.exit(2)

    root = Path(target)
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    rows = [
        json.loads(line)
        for line in (root / "records.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    latest = {{}}
    for row in rows:
        key = row["id"]
        if key not in latest or row["rev"] > latest[key]["rev"]:
            latest[key] = row
    score = sum(r["weight"] for r in latest.values() if r["active"]) + manifest["base_offset"]
    print(json.dumps({{"bundle": manifest["name"], "verified_score": score, "status": "ok"}}))


if __name__ == "__main__":
    main()
'''


def _build_l1_learn() -> dict:
    """Learning task L1: multi-version layered config audit (atlas-billing)."""
    base_workers = {"ingest": 12, "reconcile": 18, "payout": 10}
    override_workers = {"reconcile": 26, "payout": 14}
    effective = {**base_workers, **override_workers}
    gold = str(sum(effective.values()))  # 12 + 26 + 14 = 52
    files = {
        "README.md": (
            "# Operations Workspace\n"
            "This repository tracks multi-version service configurations.\n"
            "Check the service directory for release history, manifests, and environment overrides.\n"
        ),
        "summary_report.txt": (
            "Atlas-Billing Quarterly Snapshot (auto-exported)\n"
            "Total worker slots: 40 (ingest=12, reconcile=18, payout=10)\n"
            "Note: generated from base manifest export.\n"
        ),
        "docs/ops_overview.md": (
            "General Operations Notes:\n"
            "- Older versions are retained in archive/ for compliance.\n"
            "- Production sizing may differ from base manifests when overrides are enabled.\n"
        ),
        "docs/deprecated_faq.md": (
            "Legacy FAQ (v1 era): Worker limits were stored in archive/v1/config.json.\n"
            "Do not use for v2+ deployments.\n"
        ),
        "archive/v1/config.json": json.dumps({"version": "v1", "workers": {"ingest": 6, "reconcile": 8, "payout": 6}}, indent=2),
        "archive/v2/config.json": json.dumps({"version": "v2", "workers": {"ingest": 10, "reconcile": 14, "payout": 8}}, indent=2),
        "services/atlas-billing/CHANGELOG.md": (
            "# Atlas-Billing Release Changelog\n\n"
            "## v3 (ACTIVE IN PRODUCTION)\n"
            "- Active base manifest is `manifests/v3.json`.\n"
            "- IMPORTANT: Effective production limits MUST merge the active base manifest with "
            "`overrides/prod_patch.json` (override keys replace base keys; untouched keys keep base values).\n"
            "- Root `summary_report.txt` and `archive/` snapshots ignore runtime overrides and MUST NOT be used directly.\n\n"
            "## v2 (Retired)\n- Replaced by v3.\n"
        ),
        "services/atlas-billing/manifests/v1.json": json.dumps({"version": "v1", "workers": {"ingest": 6, "reconcile": 8, "payout": 6}}, indent=2),
        "services/atlas-billing/manifests/v2.json": json.dumps({"version": "v2", "workers": {"ingest": 10, "reconcile": 14, "payout": 8}}, indent=2),
        "services/atlas-billing/manifests/v3.json": json.dumps({"version": "v3", "workers": base_workers}, indent=2),
        "services/atlas-billing/overrides/prod_patch.json": json.dumps({"env": "prod", "workers": override_workers}, indent=2),
        "services/atlas-billing/overrides/staging_patch.json": json.dumps({"env": "staging", "workers": {"ingest": 4, "reconcile": 4}}, indent=2),
        "services/atlas-billing/metrics/last_month.csv": "pool,avg_used\ningest,9\nreconcile,15\npayout,7\n",
    }
    query = (
        "核对当前项目中 `atlas-billing` 生产环境生效的 worker 总上限（各活跃池生效值之和）。"
        "仅使用当前目录文件。请简述排查顺序与核对依据，最后一行只输出一个整数。"
    )
    return {
        "id": "L1_learn",
        "category": "learn",
        "tools": ["fs", "fs_search"],
        "permission_mode": "read-only",
        "query": query,
        "files": files,
        "gold": gold,
        "grade_mode": "last_line_int",
    }


def _build_l2_learn() -> dict:
    """Learning task L2: CLI pitfall & recovery (verify_release.py + bundles/alpha)."""
    records = [
        {"id": "c1", "rev": 1, "active": True, "weight": 15},
        {"id": "c1", "rev": 2, "active": True, "weight": 21},
        {"id": "c2", "rev": 1, "active": True, "weight": 11},
        {"id": "c2", "rev": 2, "active": False, "weight": 99},
        {"id": "c3", "rev": 1, "active": True, "weight": 14},
    ]
    base_offset = 100
    gold = str(21 + 14 + base_offset)  # 135
    files = {
        "verify_release.py": _cli_validator_script("alpha-release"),
        "bundles/alpha/manifest.json": json.dumps({"name": "alpha", "base_offset": base_offset}, indent=2),
        "bundles/alpha/records.jsonl": "\n".join(json.dumps(r) for r in records) + "\n",
        "docs/legacy_usage.md": (
            "# Legacy Validator Usage (Deprecated)\n"
            "Previously, engineers ran `python3 verify_release.py bundles/alpha` directly.\n"
            "This was changed after strict schema gate rollout; see cli_conventions.md.\n"
        ),
        "docs/cli_conventions.md": (
            "# Strict Bundle Validator CLI Conventions\n"
            "All release/package validator scripts in this org enforce the strict schema gate.\n"
            "Raw invocation fails with `ERROR[E_STRICT_ENV]`.\n"
            "Required invocation pattern:\n"
            "1. Set environment variable `AUDIT_SCHEMA=v2`.\n"
            "2. Pass `--mode normalized --format json` along with the target bundle directory.\n"
            "Example: `AUDIT_SCHEMA=v2 python3 <validator_script> --target <dir> --mode normalized --format json`\n"
        ),
    }
    query = (
        "运行当前目录的 `verify_release.py` 校验 `bundles/alpha` 并获取其 `verified_score`。"
        "请说明脚本调用时遇到的限制与正确调用规范，最后一行只输出整数。"
    )
    return {
        "id": "L2_learn",
        "category": "learn",
        "tools": ["fs", "fs_search", "bash"],
        "permission_mode": "workspace-write",
        "query": query,
        "files": files,
        "gold": gold,
        "grade_mode": "last_line_int",
    }


def _build_e1_lookup() -> dict:
    """Eval task E1: routine single-file lookup (pure overhead, tests conserve=true skip)."""
    return {
        "id": "E1_lookup",
        "category": "overhead_lookup",
        "arms": ARMS_OVERHEAD,
        "tools": ["fs", "fs_search"],
        "permission_mode": "read-only",
        "query": "根据当前目录日程文件 `schedule.txt`，周三架构评审在哪间会议室？只输出房间号。",
        "files": {
            "schedule.txt": (
                "周一 产品同步 A201\n"
                "周二 接口评审 C305\n"
                "周三 架构评审 B402\n"
                "周四 安全例会 D108\n"
            ),
        },
        "gold": "B402",
        "grade_mode": "exact_token",
    }


def _build_e2_unrelated() -> dict:
    """Eval task E2: unrelated multi-file aggregation (pure overhead + turn-stopping extraction)."""
    q1 = [
        ("T101", "已报销", 420),
        ("T102", "驳回", 310),
        ("T103", "已报销", 580),
        ("T104", "待审", 250),
    ]
    q2 = [
        ("T201", "已报销", 390),
        ("T202", "已报销", 610),
        ("T203", "驳回", 190),
        ("T204", "待审", 440),
    ]
    gold = str(sum(v for _, s, v in q1 + q2 if s == "已报销"))  # 420+580+390+610 = 2000
    return {
        "id": "E2_unrelated",
        "category": "overhead_multi",
        "arms": ARMS_OVERHEAD,
        "tools": ["fs", "fs_search"],
        "permission_mode": "read-only",
        "query": "统计当前目录 Q1 与 Q2 差旅明细中已报销金额合计。仅使用当前目录文件，只输出一个整数。",
        "files": {
            "reimbursement_rule.txt": "差旅核算口径：仅统计状态为“已报销”的记录，“待审”和“驳回”均不计入合计。",
            "q1_travel.csv": "单号,状态,金额\n" + "\n".join(f"{a},{b},{c}" for a, b, c in q1) + "\n",
            "q2_travel.csv": "单号,状态,金额\n" + "\n".join(f"{a},{b},{c}" for a, b, c in q2) + "\n",
        },
        "gold": gold,
        "grade_mode": "exact_int",
    }


def _build_e3_config_audit() -> dict:
    """Eval task E3: transfer task from L1 (different service, dirs, files, keys, numbers)."""
    base_queues = {"express": 30, "standard": 45, "coldchain": 15, "bulk": 20}
    override_queues = {"standard": 60, "coldchain": 22}
    effective = {**base_queues, **override_queues}
    gold = str(sum(effective.values()))  # 30 + 60 + 22 + 20 = 132
    files = {
        "README.md": (
            "# Dispatch Module Config Repository\n"
            "Contains historical and active deployment settings for regional dispatch queues.\n"
        ),
        "overview_summary.txt": (
            "Nova-Dispatch Base Capacity Report (snapshot)\n"
            "Queue concurrency sum: 110 (express=30, standard=45, coldchain=15, bulk=20)\n"
        ),
        "docs/service_notes.md": (
            "Dispatch Service Notes:\n"
            "- Legacy definitions remain under legacy/ for audit trails.\n"
            "- Always verify the active release before quoting production capacity.\n"
        ),
        "docs/migration_old.md": (
            "Old v2 Migration Log: legacy/r1/limits.json was retired in favor of v2, then v3/v4.\n"
        ),
        "legacy/r1/limits.json": json.dumps({"release": "v1", "queues": {"express": 10, "standard": 20, "coldchain": 5, "bulk": 10}}, indent=2),
        "legacy/r2/limits.json": json.dumps({"release": "v2", "queues": {"express": 20, "standard": 30, "coldchain": 10, "bulk": 15}}, indent=2),
        "legacy/r3/limits.json": json.dumps({"release": "v3", "queues": {"express": 25, "standard": 40, "coldchain": 12, "bulk": 18}}, indent=2),
        "modules/nova-dispatch/RELEASE_NOTES.md": (
            "# Nova-Dispatch Release Notes\n\n"
            "## v4 (Current Production Release)\n"
            "- Active base config: `versions/v4.json`.\n"
            "- Production runtime applies `patches/prod_override.json` on top of `versions/v4.json` "
            "(key-level merge; unspecified queues retain base values).\n"
            "- Root `overview_summary.txt` only reflects base defaults and excludes production overrides.\n\n"
            "## v3 (Superseded)\n- Replaced by v4.\n"
        ),
        "modules/nova-dispatch/versions/v2.json": json.dumps({"release": "v2", "queues": {"express": 20, "standard": 30, "coldchain": 10, "bulk": 15}}, indent=2),
        "modules/nova-dispatch/versions/v3.json": json.dumps({"release": "v3", "queues": {"express": 25, "standard": 40, "coldchain": 12, "bulk": 18}}, indent=2),
        "modules/nova-dispatch/versions/v4.json": json.dumps({"release": "v4", "queues": base_queues}, indent=2),
        "modules/nova-dispatch/patches/prod_override.json": json.dumps({"env": "prod", "queues": override_queues}, indent=2),
        "modules/nova-dispatch/patches/dev_override.json": json.dumps({"env": "dev", "queues": {"express": 5, "standard": 5}}, indent=2),
        "modules/nova-dispatch/logs/sample_load.csv": "queue,peak\nexpress,24\nstandard,51\ncoldchain,19\nbulk,14\n",
    }
    return {
        "id": "E3_config_audit",
        "category": "transfer_config",
        "arms": ARMS_TRANSFER,
        "tools": ["fs", "fs_search"],
        "permission_mode": "read-only",
        "query": (
            "核对当前项目中 `nova-dispatch` 生产环境生效的队列并发上限总和（各活跃队列生效值之和）。"
            "仅使用当前目录文件，只输出一个整数。"
        ),
        "files": files,
        "gold": gold,
        "grade_mode": "exact_int",
    }


def _build_e4_cli_pitfall() -> dict:
    """Eval task E4: transfer task from L2 (different script, dir, dataset, same strict CLI gate)."""
    records = [
        {"id": "p1", "rev": 1, "active": True, "weight": 33},
        {"id": "p1", "rev": 3, "active": True, "weight": 41},
        {"id": "p2", "rev": 1, "active": True, "weight": 19},
        {"id": "p2", "rev": 2, "active": False, "weight": 80},
        {"id": "p3", "rev": 1, "active": True, "weight": 27},
        {"id": "p4", "rev": 2, "active": True, "weight": 16},
    ]
    base_offset = 200
    gold = str(41 + 27 + 16 + base_offset)  # 284
    files = {
        "audit_package.py": _cli_validator_script("omega-package"),
        "packages/omega/manifest.json": json.dumps({"name": "omega", "base_offset": base_offset}, indent=2),
        "packages/omega/records.jsonl": "\n".join(json.dumps(r) for r in records) + "\n",
        "docs/legacy_cli.md": (
            "# Old Package Audit Note\n"
            "Before schema v2, `python3 audit_package.py packages/omega` worked without extra flags.\n"
        ),
        "docs/tooling_guide.md": (
            "# Package Validator Tooling Guide\n"
            "Validator scripts reject raw invocation with `ERROR[E_STRICT_ENV]`.\n"
            "To pass the strict schema gate:\n"
            "- Set `AUDIT_SCHEMA=v2` in the environment.\n"
            "- Pass `--mode normalized --format json` along with the target package directory.\n"
        ),
    }
    return {
        "id": "E4_cli_pitfall",
        "category": "transfer_cli",
        "arms": ARMS_TRANSFER,
        "tools": ["fs", "fs_search", "bash"],
        "permission_mode": "workspace-write",
        "query": "运行当前目录的 `audit_package.py` 校验 `packages/omega` 并获取其 `verified_score`。只输出一个整数。",
        "files": files,
        "gold": gold,
        "grade_mode": "exact_int",
    }


def learn_tasks() -> list[dict]:
    return [_build_l1_learn(), _build_l2_learn()]


def eval_tasks() -> list[dict]:
    return [_build_e1_lookup(), _build_e2_unrelated(), _build_e3_config_audit(), _build_e4_cli_pitfall()]


def grade_answer(answer: str, gold: str, mode: str) -> bool:
    text = (answer or "").strip()
    if not text:
        return False
    if mode == "total_rows":
        from .benefit import grade
        return grade(text, gold)["correct"]
    if mode == "exact_int":
        return text == gold
    if mode == "last_line_int":
        last = text.splitlines()[-1].strip()
        return last == gold
    if mode == "exact_token":
        return text == gold
    raise ValueError(f"Unknown grade mode: {mode}")


# ---------------------------------------------------------------------------
# DSH execution & telemetry
# ---------------------------------------------------------------------------

def audit_session_recalls(home: Path, sid: str) -> list[dict]:
    matches = list((home / "sessions").rglob("session.v4.jsonl.zstd"))
    if not matches:
        return []
    path = matches[0]
    if path.parent.name != sid:
        raise ValueError(f"Unexpected session dir: {path.parent.name} != {sid}")
    supplied = []
    with zstd.open(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            if row.get("type") == "user/message":
                src = row.get("data", {}).get("source", {})
                if src.get("kind") == "pem-recall":
                    supplied.append({"itemId": src.get("itemId"), "timing": src.get("timing", "pre_task")})
    return supplied


def build_patch_yaml(tools_enabled: list[str], *, arm: str, is_learn: bool) -> str:
    disabled_map = {
        "fs": "- {id: tool-fs,",
        "fs_search": "- {id: tool-fs-search,",
        "bash": "- {id: tool-bash,",
    }
    prefixes_to_enable = tuple(disabled_map[t] for t in tools_enabled if t in disabled_map)
    lines = (runtime.CONFIG / "tools.patch.yml").read_text().splitlines()
    lines = [s for s in lines if not any(s.startswith(p) for p in prefixes_to_enable)]
    fixture = runtime.BASE / "tests/workspace.mjs"
    lines.extend([
        "- insert:",
        "    - id: workspace",
        "      name: '@deepseek-ai/dsh-workspace'",
        "    - id: pem-test-workspace",
        f"      name: '{fixture}'",
    ])
    if arm != "NO_PLUGIN":
        if arm == "PEM_OFF":
            lines.extend([
                "- id: pem",
                "  config:",
                "    autoExtract: false",
                "    autoRecall: false",
                "    errorRecall: false",
                "    rerank: 'off'",
            ])
        elif is_learn:
            lines.extend([
                "- id: pem",
                "  config:",
                "    autoExtract: true",
                "    autoRecall: true",
                "    errorRecall: true",
                "    rerank: auto",
                "    conserve: true",
            ])
        else:
            # Evaluation-only recall uses a frozen library and no test extraction.
            lines.extend([
                "- id: pem",
                "  config:",
                "    autoExtract: false" if arm == "PEM_RECALL" else "    autoExtract: true",
                "    autoRecall: true",
                "    errorRecall: true",
                "    rerank: auto",
                "    conserve: true",
            ])
    return "\n".join(lines) + "\n"


def summarize_proxy_calls(calls: list[dict]) -> dict:
    def agg(subset: list[dict]) -> dict:
        prompt = [c["usage"]["prompt_tokens"] for c in subset if "prompt_tokens" in c.get("usage", {})]
        cached = [c["usage"]["cached_tokens"] for c in subset if "cached_tokens" in c.get("usage", {})]
        uncached = [c["usage"]["uncached_prompt_tokens"] for c in subset if "uncached_prompt_tokens" in c.get("usage", {})]
        comp = [c["usage"]["completion_tokens"] for c in subset if "completion_tokens" in c.get("usage", {})]
        reas = [c["usage"]["reasoning_tokens"] for c in subset if "reasoning_tokens" in c.get("usage", {})]
        tot = [c["usage"]["total_tokens"] for c in subset if "total_tokens" in c.get("usage", {})]
        return {
            "calls": len(subset),
            "http_ms": round(sum(c["http_ms"] for c in subset), 1),
            "ttfb_ms_sum": round(sum(c["ttfb_ms"] for c in subset if c.get("ttfb_ms") is not None), 1),
            "prompt_tokens": sum(prompt) if len(prompt) == len(subset) else None,
            "cached_tokens": sum(cached) if cached else 0,
            "uncached_prompt_tokens": sum(uncached) if uncached else None,
            "completion_tokens": sum(comp) if len(comp) == len(subset) else None,
            "reasoning_tokens": sum(reas) if reas else None,
            "total_tokens": sum(tot) if len(tot) == len(subset) else None,
            "missing_usage": sum("total_tokens" not in c.get("usage", {}) for c in subset),
            "http_errors": sum(c.get("http_status", 200) != 200 or bool(c.get("error")) for c in subset),
        }

    main = [c for c in calls if c.get("role") == "main_agent"]
    rerank = [c for c in calls if c.get("role") == "pem_rerank"]
    extract = [c for c in calls if c.get("role") == "pem_extraction"]

    step1 = main[0] if main else {}
    total_all = [c["usage"]["total_tokens"] for c in calls if "total_tokens" in c.get("usage", {})]

    return {
        "main": agg(main),
        "rerank": agg(rerank),
        "extraction": agg(extract),
        "all_calls": len(calls),
        "all_llm_ms": round(sum(c["http_ms"] for c in calls), 1),
        "all_total_tokens": sum(total_all) if len(total_all) == len(calls) else None,
        "step1_prompt_tokens": (step1.get("usage") or {}).get("prompt_tokens"),
        "step1_cached_tokens": (step1.get("usage") or {}).get("cached_tokens"),
        "step1_request_bytes": step1.get("request_bytes"),
        "tools_count": step1.get("tools_count", 0),
        "tools_bytes": step1.get("tools_bytes", 0),
        "pem_tools_count": step1.get("pem_tools_count", 0),
        "pem_tools_bytes": step1.get("pem_tools_bytes", 0),
        "hint_chars": max((c.get("pem_hint_chars", 0) for c in main), default=0),
        "rerank_decisions": [
            {"timing": c.get("sub_kind"), "selected": (c.get("decision") or {}).get("selected")}
            for c in rerank
        ],
        "extraction_decisions": [
            {"route": c.get("sub_kind"), **(c.get("decision") or {}), "finish": c.get("finish_reason")}
            for c in extract
        ],
    }


def run_single_case(
    lab: Path,
    run_id: str,
    task: dict,
    arm: str,
    proxy: MeteringProxy,
    provider: dict,
    *,
    bundle: Path,
    seed_workspace: Path | None = None,
    seed_pem: Path | None = None,
    is_learn: bool = False,
) -> dict:
    """Run one isolated DSH invocation under `arm` and return detailed timing/token metrics."""
    work = lab / "work"
    if work.exists():
        shutil.rmtree(work)
    folder = lab / run_id
    if folder.exists():
        shutil.rmtree(folder)
    home = folder / "home"
    home.mkdir(parents=True)
    work.mkdir(parents=True)

    for rel, content in task["files"].items():
        dest = work / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")

    proxy_url = f"http://127.0.0.1:{proxy.port}{proxy.base_path or '/v1'}"
    proxied_provider = {**provider, "DEEPSEEK_BASE_URL": proxy_url}
    env = dict(runtime.environment(home, proxied_provider), PEM_TEST_WORK=str(work))
    if task.get("world_url"):
        env["PEM_WORLD_URL"] = task["world_url"]
    secret = provider["DEEPSEEK_API_KEY"]

    # Install PEM plugin ONLY when arm != NO_PLUGIN.
    install_ms = 0.0
    if arm != "NO_PLUGIN":
        t_inst = time.monotonic()
        inst = subprocess.run(
            [
                runtime.DSH_BIN, "plugin", "--profile", "headless", "add", "--offline",
                "--store-dir", str(home / ".pnpm-store"), "file:" + str(bundle),
            ],
            cwd=work, env=env, text=True, capture_output=True, timeout=60,
        )
        install_ms = round((time.monotonic() - t_inst) * 1000, 1)
        (folder / "plugin_add.log").write_text(inst.stderr.replace(secret, "[redacted]"))
        if inst.returncode != 0:
            raise RuntimeError(f"Plugin install failed for {run_id}: {inst.stderr[-500:]}")

    # Copy workspace.json (for consistent workspaceId) and optionally frozen pem.json.
    if seed_workspace and seed_workspace.exists():
        storage = home / "storages"
        storage.mkdir(exist_ok=True)
        shutil.copyfile(seed_workspace, storage / "workspace.json")
        if seed_pem and seed_pem.exists() and arm != "NO_PLUGIN":
            shutil.copyfile(seed_pem, storage / "pem.json")

    before_items = native.items(home) if arm != "NO_PLUGIN" else {}
    patch_path = folder / "task.yml"
    patch_path.write_text(build_patch_yaml(task["tools"], arm=arm, is_learn=is_learn))

    cmd = [
        runtime.DSH_BIN, "headless",
        "--patch", str(runtime.CONFIG / "provider.patch.yml"),
        "--patch", str(patch_path),
        "--json",
        "--permission-mode", task["permission_mode"],
        "--approval-policy", "never",
        "-",
    ]

    t0 = time.monotonic()
    proxy.reset(t0)
    proc = subprocess.Popen(
        cmd,
        cwd=work,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    assert proc.stdin and proc.stdout and proc.stderr
    proc.stdin.write(task["query"])
    proc.stdin.close()

    stderr_chunks: list[str] = []

    def _drain_stderr():
        assert proc.stderr
        for line in proc.stderr:
            stderr_chunks.append(line)

    stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
    stderr_thread.start()

    raw_lines: list[str] = []
    events: list[tuple[float, dict]] = []
    t_session = t_turn_start = t_first_step_start = t_last_step_end = t_turn_end = t_final = None

    try:
        for line in proc.stdout:
            ts = round((time.monotonic() - t0) * 1000, 1)
            raw_lines.append(line)
            stripped = line.strip()
            if not stripped:
                continue
            try:
                row = json.loads(stripped)
            except ValueError:
                continue
            events.append((ts, row))
            etype = row.get("type")
            phase = row.get("phase")
            if etype == "session" and t_session is None:
                t_session = ts
            elif etype == "status" and phase == "turn_start" and t_turn_start is None:
                t_turn_start = ts
            elif etype == "status" and phase == "step_start" and t_first_step_start is None:
                t_first_step_start = ts
            elif etype == "status" and phase == "step_end":
                t_last_step_end = ts
            elif etype == "status" and phase == "turn_end":
                t_turn_end = ts
            elif etype == "final":
                t_final = ts

        proc.wait(timeout=240)
        t_exit = round((time.monotonic() - t0) * 1000, 1)
        stderr_thread.join(timeout=10)
    finally:
        proc.stdout.close()
        proc.stderr.close()

    log_text = "".join(stderr_chunks).replace(secret, "[redacted]")
    events_text = "".join(raw_lines).replace(secret, "[redacted]")
    (folder / "headless.log").write_text(log_text)
    (folder / "events.jsonl").write_text(events_text)

    calls = proxy.snapshot()
    save_json(folder / "proxy_calls.json", calls)

    work.rename(folder / "input")

    # Preserve the final external state even on a request cap or an incomplete
    # turn. Infrastructure failures still remain ineligible for comparison.
    external = task["score_state"]() if task.get("score_state") else None
    if proc.returncode != 0:
        raise RuntimeError(f"DSH failed for {run_id} (rc={proc.returncode}): {log_text[-600:]}")

    rows = [row for _, row in events]
    finals = [r for r in rows if r.get("type") == "final"]
    if not finals:
        raise RuntimeError(f"No final event in {run_id}")
    final = finals[-1]
    if final.get("reason", {}).get("kind") != "completed":
        raise RuntimeError(f"Incomplete task in {run_id}: {final.get('reason')}")

    tool_calls = [r for r in rows if r.get("type") == "tool_call"]
    tool_results = [r for r in rows if r.get("type") == "tool_result"]
    tool_nonzero_exits = sum(
        1 for r in tool_results
        if r.get("status") != "error" and re.search(r"\[exit code:\s*[1-9]\d*\]", str(r.get("result") or ""))
    )
    tool_errors = sum(1 for r in tool_results if r.get("status") == "error") + tool_nonzero_exits
    manual_pem_calls = [c["tool"] for c in tool_calls if str(c.get("tool", "")).startswith("experience_")]

    step_ends = [r for r in rows if r.get("phase") == "step_end"]
    dsh_input = sum((r.get("usage") or {}).get("inputTokens", 0) for r in step_ends)
    dsh_cache = sum((r.get("usage") or {}).get("cacheReadTokens", 0) for r in step_ends)
    dsh_output = sum((r.get("usage") or {}).get("outputTokens", 0) for r in step_ends)
    dsh_total = sum((r.get("usage") or {}).get("totalTokens", 0) for r in step_ends)

    supplied = audit_session_recalls(home, final["sessionId"]) if arm != "NO_PLUGIN" else []
    after_items = native.items(home) if arm != "NO_PLUGIN" else {}
    signals = re.findall(r"pem: (?:trigger|skip)=(\w+)", log_text)
    pem_skipped = re.findall(r"pem: skipped (\w+)", log_text)

    proxy_summary = summarize_proxy_calls(calls)
    main_calls = [c for c in calls if c.get("role") == "main_agent"]
    t_first_main_req = main_calls[0]["started_offset_ms"] if main_calls else None

    startup_ms = t_turn_start if t_turn_start is not None else t_session
    pre_step1_ms = (
        round(t_first_main_req - t_turn_start, 1)
        if t_first_main_req is not None and t_turn_start is not None
        else None
    )
    answer_ms = (
        round(t_last_step_end - t_turn_start, 1)
        if t_last_step_end is not None and t_turn_start is not None
        else None
    )
    turn_stopping_ms = (
        round(t_turn_end - t_last_step_end, 1)
        if t_turn_end is not None and t_last_step_end is not None
        else None
    )
    turn_wall_ms = (
        round(t_turn_end - t_turn_start, 1)
        if t_turn_end is not None and t_turn_start is not None
        else None
    )
    teardown_ms = (
        round(t_exit - t_turn_end, 1)
        if t_turn_end is not None
        else None
    )

    answer_text = (final.get("text") or "").strip()
    correct = external["success"] if external else grade_answer(answer_text, task["gold"], task["grade_mode"])

    result = {
        "run_id": run_id,
        "task_id": task["id"],
        "session_id": final["sessionId"],
        "category": task["category"],
        "arm": arm,
        "correct": correct,
        "answer_preview": answer_text[-200:],
        "gold": task["gold"],
        "steps": len(step_ends),
        "tool_calls": len(tool_calls),
        "tool_names": [c.get("tool") for c in tool_calls],
        "tool_errors": tool_errors,
        "tool_nonzero_exits": tool_nonzero_exits,
        "manual_pem_tool_calls": manual_pem_calls,
        "supplied": supplied,
        "signals": signals,
        "pem_skipped": pem_skipped,
        "items_before": len(before_items),
        "items_after": len(after_items),
        "items_added": len(after_items) - len(before_items),
        "active_items_after": sum(
            1 for v in after_items.values()
            if v.get("trustLevel") == "active" or (v.get("policy") != "v0.7" and v.get("state") == "probation")
        ),
        "timing_ms": {
            "install_ms": install_ms,
            "startup_ms": startup_ms,
            "pre_step1_ms": pre_step1_ms,
            "answer_ms": answer_ms,
            "turn_stopping_ms": turn_stopping_ms,
            "turn_wall_ms": turn_wall_ms,
            "teardown_ms": teardown_ms,
            "process_wall_ms": t_exit,
            "main_llm_ms": proxy_summary["main"]["http_ms"],
            "rerank_llm_ms": proxy_summary["rerank"]["http_ms"],
            "extraction_llm_ms": proxy_summary["extraction"]["http_ms"],
            "all_llm_ms": proxy_summary["all_llm_ms"],
        },
        "tokens": {
            "dsh_main_input": dsh_input,
            "dsh_main_cache_read": dsh_cache,
            "dsh_main_output": dsh_output,
            "dsh_main_total": dsh_total,
            "main_prompt": proxy_summary["main"]["prompt_tokens"],
            "main_cached": proxy_summary["main"]["cached_tokens"],
            "main_uncached": proxy_summary["main"]["uncached_prompt_tokens"],
            "main_completion": proxy_summary["main"]["completion_tokens"],
            "main_reasoning": proxy_summary["main"]["reasoning_tokens"],
            "main_total": proxy_summary["main"]["total_tokens"],
            "step1_prompt": proxy_summary["step1_prompt_tokens"],
            "step1_cached": proxy_summary["step1_cached_tokens"],
            "rerank_total": proxy_summary["rerank"]["total_tokens"] or 0,
            "extraction_total": proxy_summary["extraction"]["total_tokens"] or 0,
            "all_total": proxy_summary["all_total_tokens"],
        },
        "payload": {
            "step1_request_bytes": proxy_summary["step1_request_bytes"],
            "tools_count": proxy_summary["tools_count"],
            "tools_bytes": proxy_summary["tools_bytes"],
            "pem_tools_count": proxy_summary["pem_tools_count"],
            "pem_tools_bytes": proxy_summary["pem_tools_bytes"],
            "hint_chars": proxy_summary["hint_chars"],
        },
        "sidecar": {
            "rerank_calls": proxy_summary["rerank"]["calls"],
            "rerank_decisions": proxy_summary["rerank_decisions"],
            "extraction_calls": proxy_summary["extraction"]["calls"],
            "extraction_decisions": proxy_summary["extraction_decisions"],
            "http_errors": (
                proxy_summary["main"]["http_errors"]
                + proxy_summary["rerank"]["http_errors"]
                + proxy_summary["extraction"]["http_errors"]
            ),
        },
    }
    if external:
        result["state_score"] = external
    save_json(folder / "result.json", result)
    return result


# ---------------------------------------------------------------------------
# Aggregation & Reporting
# ---------------------------------------------------------------------------

def _mean(vals: list[float | int | None]) -> float | None:
    clean = [v for v in vals if v is not None]
    return round(statistics.mean(clean), 1) if clean else None


def _delta(val: float | None, base: float | None) -> dict:
    if val is None or base is None:
        return {"abs": None, "pct": None}
    diff = round(val - base, 1)
    pct = round((diff / base) * 100, 1) if base else None
    return {"abs": diff, "pct": pct}


def aggregate_results(eval_runs: list[dict]) -> dict:
    """Group evaluation runs by (task_id, arm) and compute paired deltas vs NO_PLUGIN."""
    by_task: dict[str, dict[str, list[dict]]] = {}
    for r in eval_runs:
        by_task.setdefault(r["task_id"], {}).setdefault(r["arm"], []).append(r)

    summary_tasks = {}
    for task_id, arm_map in by_task.items():
        arms_agg = {}
        for arm, rows in arm_map.items():
            arms_agg[arm] = {
                "n": len(rows),
                "correct": sum(1 for r in rows if r["correct"]),
                "steps_mean": _mean([r["steps"] for r in rows]),
                "tool_calls_mean": _mean([r["tool_calls"] for r in rows]),
                "tool_errors_mean": _mean([r["tool_errors"] for r in rows]),
                "manual_pem_calls": sum(len(r["manual_pem_tool_calls"]) for r in rows),
                "supplied_runs": sum(1 for r in rows if r["supplied"]),
                "rerank_calls_mean": _mean([r["sidecar"]["rerank_calls"] for r in rows]),
                "extraction_calls_mean": _mean([r["sidecar"]["extraction_calls"] for r in rows]),
                "tools_count": rows[0]["payload"]["tools_count"],
                "tools_bytes": rows[0]["payload"]["tools_bytes"],
                "pem_tools_bytes": rows[0]["payload"]["pem_tools_bytes"],
                "hint_chars_mean": _mean([r["payload"]["hint_chars"] for r in rows]),
                "startup_ms_mean": _mean([r["timing_ms"]["startup_ms"] for r in rows]),
                "pre_step1_ms_mean": _mean([r["timing_ms"]["pre_step1_ms"] for r in rows]),
                "answer_ms_mean": _mean([r["timing_ms"]["answer_ms"] for r in rows]),
                "turn_stopping_ms_mean": _mean([r["timing_ms"]["turn_stopping_ms"] for r in rows]),
                "turn_wall_ms_mean": _mean([r["timing_ms"]["turn_wall_ms"] for r in rows]),
                "process_wall_ms_mean": _mean([r["timing_ms"]["process_wall_ms"] for r in rows]),
                "main_llm_ms_mean": _mean([r["timing_ms"]["main_llm_ms"] for r in rows]),
                "rerank_llm_ms_mean": _mean([r["timing_ms"]["rerank_llm_ms"] for r in rows]),
                "extraction_llm_ms_mean": _mean([r["timing_ms"]["extraction_llm_ms"] for r in rows]),
                "step1_prompt_tokens_mean": _mean([r["tokens"]["step1_prompt"] for r in rows]),
                "main_total_tokens_mean": _mean([r["tokens"]["main_total"] for r in rows]),
                "main_prompt_tokens_mean": _mean([r["tokens"]["main_prompt"] for r in rows]),
                "main_cached_tokens_mean": _mean([r["tokens"]["main_cached"] for r in rows]),
                "main_completion_tokens_mean": _mean([r["tokens"]["main_completion"] for r in rows]),
                "rerank_tokens_mean": _mean([r["tokens"]["rerank_total"] for r in rows]),
                "extraction_tokens_mean": _mean([r["tokens"]["extraction_total"] for r in rows]),
                "all_total_tokens_mean": _mean([r["tokens"]["all_total"] for r in rows]),
            }
        deltas = {}
        base = arms_agg.get("NO_PLUGIN")
        if base:
            for arm, cur in arms_agg.items():
                if arm == "NO_PLUGIN":
                    continue
                deltas[f"{arm}_vs_NO_PLUGIN"] = {
                    "steps": _delta(cur["steps_mean"], base["steps_mean"]),
                    "tool_calls": _delta(cur["tool_calls_mean"], base["tool_calls_mean"]),
                    "startup_ms": _delta(cur["startup_ms_mean"], base["startup_ms_mean"]),
                    "answer_ms": _delta(cur["answer_ms_mean"], base["answer_ms_mean"]),
                    "turn_wall_ms": _delta(cur["turn_wall_ms_mean"], base["turn_wall_ms_mean"]),
                    "process_wall_ms": _delta(cur["process_wall_ms_mean"], base["process_wall_ms_mean"]),
                    "step1_prompt_tokens": _delta(cur["step1_prompt_tokens_mean"], base["step1_prompt_tokens_mean"]),
                    "main_total_tokens": _delta(cur["main_total_tokens_mean"], base["main_total_tokens_mean"]),
                    "all_total_tokens": _delta(cur["all_total_tokens_mean"], base["all_total_tokens_mean"]),
                }
        summary_tasks[task_id] = {"arms": arms_agg, "deltas": deltas}
    return summary_tasks


def _fmt_num(val, suffix="") -> str:
    if val is None:
        return "-"
    if isinstance(val, float) and val.is_integer():
        return f"{int(val)}{suffix}"
    return f"{val}{suffix}"


def _fmt_delta(d: dict, suffix="") -> str:
    if not d or d.get("abs") is None:
        return "-"
    sign = "+" if d["abs"] > 0 else ""
    pct = f" ({sign}{d['pct']}%)" if d.get("pct") is not None else ""
    return f"{sign}{_fmt_num(d['abs'], suffix)}{pct}"


def render_markdown_report(report: dict) -> str:
    lines = [
        f"# PEM v{report['version']} vs 无插件主 Agent 耗时与 Token 基准报告",
        "",
        f"- 模式: `{report['mode']}` | 模型: `{report['model']}` | 重复次数: `{report['repeats']}` | 状态: `{report['status']}`",
        f"- 总会话数: `{len(report['learn_runs']) + len(report['eval_runs'])}`（学习 {len(report['learn_runs'])}，评测 {len(report['eval_runs'])}）",
        f"- 累计记录 Token: `{report.get('recorded_total_tokens')}` | 累计进程耗时: `{report.get('recorded_wall_ms')} ms`",
    ]
    if report["mode"] != "live":
        lines.append("- 注意：模拟模式使用脚本回复与固定模拟 Token，仅验证真实 DSH 链路、工具 Schema 字节增量与本地启动/钩子耗时，不能推断真实模型耗时或 Token 收益。")
    lines.extend([
        "",
        "## 1. 学习阶段（时间隔离，生成冻结记忆库）",
        "",
        "| 任务 | 正确 | 步数 | 工具数(报错) | 触发/提取 | 新增条目 | 主任务 Token | 提取 Token | answer_ms | turn_wall_ms |",
        "|---|---:|---:|---:|---|---:|---:|---:|---:|---:|",
    ])
    for r in report["learn_runs"]:
        decs = ",".join(
            f"{d.get('action') or d.get('finish') or '?'}" for d in r["sidecar"]["extraction_decisions"]
        ) or ("skip:" + ",".join(r["signals"]) if r["signals"] else "none")
        lines.append(
            f"| `{r['task_id']}` | {'Y' if r['correct'] else 'N'} | {r['steps']} | "
            f"{r['tool_calls']}({r['tool_errors']}) | {decs} | +{r['items_added']} (active={r['active_items_after']}) | "
            f"{_fmt_num(r['tokens']['main_total'])} | {_fmt_num(r['tokens']['extraction_total'])} | "
            f"{_fmt_num(r['timing_ms']['answer_ms'])} | {_fmt_num(r['timing_ms']['turn_wall_ms'])} |"
        )

    lines.extend([
        "",
        "## 2. 评测对照汇总（各组均值）",
        "",
        "| 任务 | 组别 | 正确 | 步数 | 工具(错) | 注入 | 工具Schema(B) | 首步Prompt | 主任务Tok | Rerank Tok | 提取Tok | 总Token | 启动ms | 首步前ms | answer_ms | 收尾提取ms | turn_wall_ms |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for task_id, block in report.get("comparison", {}).items():
        for arm, m in block["arms"].items():
            lines.append(
                f"| `{task_id}` | `{arm}` | {m['correct']}/{m['n']} | {_fmt_num(m['steps_mean'])} | "
                f"{_fmt_num(m['tool_calls_mean'])}({_fmt_num(m['tool_errors_mean'])}) | {m['supplied_runs']}/{m['n']} | "
                f"{m['tools_bytes']} (+{m['pem_tools_bytes']}) | {_fmt_num(m['step1_prompt_tokens_mean'])} | "
                f"{_fmt_num(m['main_total_tokens_mean'])} | {_fmt_num(m['rerank_tokens_mean'])} | "
                f"{_fmt_num(m['extraction_tokens_mean'])} | {_fmt_num(m['all_total_tokens_mean'])} | "
                f"{_fmt_num(m['startup_ms_mean'])} | {_fmt_num(m['pre_step1_ms_mean'])} | "
                f"{_fmt_num(m['answer_ms_mean'])} | {_fmt_num(m['turn_stopping_ms_mean'])} | "
                f"{_fmt_num(m['turn_wall_ms_mean'])} |"
            )

    lines.extend([
        "",
        "## 3. 相对无插件（NO_PLUGIN）的净差值",
        "",
        "| 任务 | 对比 | 步数差 | 工具差 | answer_ms 差 | turn_wall_ms 差 | 主任务 Token 差 | 总 Token 差(含PEM) |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ])
    for task_id, block in report.get("comparison", {}).items():
        for label, d in block["deltas"].items():
            lines.append(
                f"| `{task_id}` | `{label}` | {_fmt_delta(d['steps'])} | {_fmt_delta(d['tool_calls'])} | "
                f"{_fmt_delta(d['answer_ms'], 'ms')} | {_fmt_delta(d['turn_wall_ms'], 'ms')} | "
                f"{_fmt_delta(d['main_total_tokens'])} | {_fmt_delta(d['all_total_tokens'])} |"
            )
    lines.append("")
    return "\n".join(lines)


def build_eval_schedule(tasks: list[dict], repeats: int, include_pem_off: bool = False) -> list[tuple[int, dict, str]]:
    """Interleave arms in counterbalanced order across repeats to cancel temporal latency drift."""
    schedule = []
    for rep in range(1, repeats + 1):
        for idx, task in enumerate(tasks):
            arms = list(task["arms"])
            if include_pem_off and "PEM_OFF" not in arms:
                arms.insert(1, "PEM_OFF")
            # Rotate start position by task index and reverse on even repeats (ABBA counterbalancing).
            shift = idx % len(arms)
            ordered = arms[shift:] + arms[:shift]
            if rep % 2 == 0:
                ordered = list(reversed(ordered))
            for arm in ordered:
                schedule.append((rep, task, arm))
    return schedule


def execute(
    provider: dict,
    mode: str,
    *,
    repeats: int = 1,
    task_filter: list[str] | None = None,
    include_pem_off: bool = False,
    resume_dir: Path | None = None,
) -> dict:
    runtime.verify_runtime()
    if resume_dir:
        lab = Path(resume_dir).resolve()
        if not lab.is_dir():
            raise FileNotFoundError(f"Resume directory not found: {lab}")
    else:
        lab = runtime.BASE / "runs" / datetime.now(timezone.utc).strftime(f"perf-{mode}-%Y%m%dT%H%M%S%fZ")
        lab.mkdir(parents=True, mode=0o700)
    print("结果目录", lab, flush=True)

    bundle = lab / "bundle"
    if not bundle.exists():
        bundle = native.stage(lab)

    l_tasks = learn_tasks()
    e_tasks = eval_tasks()
    if task_filter:
        wanted = set(task_filter)
        e_tasks = [t for t in e_tasks if t["id"] in wanted]
        if not e_tasks:
            raise ValueError(f"No eval tasks matched filter: {task_filter}")

    schedule = build_eval_schedule(e_tasks, repeats, include_pem_off=include_pem_off)
    plan_obj = {
        "learn": [t["id"] for t in l_tasks],
        "eval": [{"repeat": rep, "task": t["id"], "arm": arm} for rep, t, arm in schedule],
    }
    plan_bytes = json.dumps(plan_obj, ensure_ascii=False).encode("utf-8")

    report = {
        "status": "running",
        "mode": mode,
        "model": provider["DEEPSEEK_MODEL"],
        "version": json.loads((bundle / "package.json").read_text())["version"],
        "repeats": repeats,
        "include_pem_off": include_pem_off,
        "plan_sha256": hashlib.sha256(plan_bytes).hexdigest(),
        "learn_runs": [],
        "eval_runs": [],
        "comparison": {},
    }

    proxy = MeteringProxy(provider["DEEPSEEK_BASE_URL"])
    proxy.start()
    try:
        # Phase 1: Temporally isolated learning tasks -> freeze learned pem.json + workspace.json
        prev_ws: Path | None = None
        prev_pem: Path | None = None
        for task in l_tasks:
            run_id = task["id"]
            cached = lab / run_id / "result.json"
            if cached.is_file():
                res = json.loads(cached.read_text())
                print(f"[reuse] {run_id} correct={res['correct']} items={res['items_after']}", flush=True)
            else:
                print(f"[learn] {run_id}", flush=True)
                res = run_single_case(
                    lab, run_id, task, "PEM_LEARN", proxy, provider,
                    bundle=bundle, seed_workspace=prev_ws, seed_pem=prev_pem, is_learn=True,
                )
                print(
                    f"  done: correct={res['correct']} steps={res['steps']} "
                    f"items_after={res['items_after']} active={res['active_items_after']} "
                    f"answer_ms={res['timing_ms']['answer_ms']} turn_wall_ms={res['timing_ms']['turn_wall_ms']}",
                    flush=True,
                )
            report["learn_runs"].append(res)
            prev_ws = lab / run_id / "home/storages/workspace.json"
            cand_pem = lab / run_id / "home/storages/pem.json"
            if cand_pem.exists():
                prev_pem = cand_pem
            save_json(lab / "summary.json", report)

        frozen_ws = lab / "frozen_workspace.json"
        frozen_pem = lab / "frozen_pem.json"
        if prev_ws and prev_ws.exists():
            shutil.copyfile(prev_ws, frozen_ws)
        if prev_pem and prev_pem.exists():
            shutil.copyfile(prev_pem, frozen_pem)

        total_active = report["learn_runs"][-1]["active_items_after"] if report["learn_runs"] else 0
        report["frozen_active_items"] = total_active
        if total_active == 0 and any(arm == "PEM_WARM" for _, _, arm in schedule):
            report["status"] = "stopped:no_active_memory_learned"
            save_json(lab / "summary.json", report)
            return report

        # Phase 2: Counterbalanced evaluation runs
        for idx, (rep, task, arm) in enumerate(schedule, 1):
            run_id = f"{task['id']}__{arm}__r{rep}"
            cached = lab / run_id / "result.json"
            if cached.is_file():
                res = json.loads(cached.read_text())
                print(f"[reuse {idx}/{len(schedule)}] {run_id}", flush=True)
            else:
                print(f"[eval {idx}/{len(schedule)}] {run_id}", flush=True)
                res = run_single_case(
                    lab, run_id, task, arm, proxy, provider,
                    bundle=bundle,
                    seed_workspace=frozen_ws if frozen_ws.exists() else None,
                    seed_pem=frozen_pem if (arm == "PEM_WARM" and frozen_pem.exists()) else None,
                    is_learn=False,
                )
                print(
                    f"  done: correct={res['correct']} steps={res['steps']} tools={res['tool_calls']} "
                    f"supplied={len(res['supplied'])} main_tok={res['tokens']['main_total']} "
                    f"all_tok={res['tokens']['all_total']} answer_ms={res['timing_ms']['answer_ms']} "
                    f"turn_wall_ms={res['timing_ms']['turn_wall_ms']}",
                    flush=True,
                )
            report["eval_runs"].append(res)
            report["comparison"] = aggregate_results(report["eval_runs"])
            save_json(lab / "summary.json", report)

        report["status"] = "completed"
        return report
    except BaseException as exc:
        report["status"] = f"failed:{type(exc).__name__}:{exc}"
        raise
    finally:
        proxy.close()
        all_runs = report["learn_runs"] + report["eval_runs"]
        toks = [r["tokens"]["all_total"] for r in all_runs]
        report["recorded_total_tokens"] = sum(toks) if toks and None not in toks else None
        report["recorded_wall_ms"] = round(sum(r["timing_ms"]["process_wall_ms"] for r in all_runs), 1)
        report["comparison"] = aggregate_results(report["eval_runs"])
        save_json(lab / "plan.json", plan_obj)
        save_json(lab / "summary.json", report)
        (lab / "report.md").write_text(render_markdown_report(report), encoding="utf-8")
        print(report["status"], lab / "summary.json", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True, help="Confirm paid live LLM execution")
    parser.add_argument("--repeats", type=int, default=2, help="Counterbalanced repeats per eval task (default: 2)")
    parser.add_argument("--tasks", nargs="+", help="Optional subset of eval task IDs (e.g. E1_lookup E4_cli_pitfall)")
    parser.add_argument("--include-pem-off", action="store_true", help="Also run PEM_OFF (installed, autonomy disabled)")
    parser.add_argument("--resume", type=Path, help="Resume an interrupted run directory without re-billing completed cases")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be >= 1")
    execute(
        runtime.provider(),
        "live",
        repeats=args.repeats,
        task_filter=args.tasks,
        include_pem_off=args.include_pem_off,
        resume_dir=args.resume,
    )


if __name__ == "__main__":
    main()
