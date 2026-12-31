"""Offline systematic diagnostic pipeline for PEM v0.7.0 autonomous extraction baseline.

Read-only over frozen baseline (`baseline-v070-20261229T111329779879Z`), P01 (`p01-20261229T110339601470Z`),
and raw trace sources. Zero external LLM API calls; zero mutations to official plugin or existing runs.
Outputs structured artifacts under `experiments/autonomous/runs/diag-v070-20261230/`.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import random
import re
import statistics
import subprocess
import sys
from typing import Any

from . import baseline, runtime, trace_batch as traces

BASE = runtime.BASE
BASELINE_LAB = BASE / "runs/baseline-v070-20261229T111329779879Z"
P01_LAB = BASE / "runs/p01-20261229T110339601470Z"
OUT_DIR = BASE / "runs/diag-v070-20261230"
REPLAY_MJS = BASE / "diagnose_replay.mjs"

SEED = 20261230

# Exact regexes mirrored from frozen/plugin/autonomous/learn.js
SENSITIVE_PARTS = [
    ("keyword_kv", re.compile(r"\b(?:password|passwd|pwd|secret|access[_-]?token|api[_-]?key|authorization|token)\b[\"']?\s*[:=]", re.I)),
    ("cn_secret_kv", re.compile(r"(?:密码|密钥|令牌)\s*[:：=是]")),
    ("bearer", re.compile(r"\bBearer\s+", re.I)),
    ("api_key_prefix", re.compile(r"\b(?:sk-|ghp_|github_pat_)[\w-]{10,}")),
    ("private_key", re.compile(r"-----BEGIN .*PRIVATE KEY", re.I)),
    ("email", re.compile(r"[\w.+-]+@[\w.-]+\.[a-z]{2,}", re.I)),
    ("cn_phone", re.compile(r"\b1[3-9]\d{9}\b")),
]
OPT_OUT_RE = re.compile(r"不要(?:记录|记住|保存|提取)|别记住|do not (?:remember|store|save)", re.I)
TRANSIENT_RE = re.compile(r"取消操作|拒绝授权|用户拒绝|\b(cancelled|canceled|user denied|user rejected|aborted)\b", re.I)
SCRUB_USER_RE = re.compile(r"/(Users|home)/[^/\s]+")
WIN_USER_RE = re.compile(r"(?i)([a-z]:\\Users\\)[^\\\s]+")

LISTING_TOOLS = {"glob", "ls", "list_directory", "list_dir", "find"}
LOOKUP_TOOLS = LISTING_TOOLS | {"read", "read_file", "grep", "search", "rg", "stat"}

# Heuristics for automated P3 leakage / specificity scanning (clearly separated from human semantic audit)
PATH_LEAK_RE = re.compile(
    r"(?:(?:/(?:Users|home|var|etc|opt|tmp|srv|Volumes)/[^\s\"'`,;)]{3,})"
    r"|(?:[A-Za-z]:\\[^\s\"'`,;)]{3,})"
    r"|(?:(?:src|app|lib|pkg|cmd|internal|packages|tests?|components|server|client|pages|routes|api|config|scripts)/[A-Za-z0-9_.\-/]{3,})"
    r"|(?:\b[a-zA-Z0-9_\-]+\.(?:ts|tsx|js|jsx|mjs|cjs|py|go|rs|java|cpp|c|h|json|yaml|yml|toml|sql|sh|md|css|html|vue|svelte|env)\b))"
)
URL_LEAK_RE = re.compile(r"https?://[^\s\"'`,;)]+")
HASH_UUID_RE = re.compile(r"\b(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{16,40})\b", re.I)
LINE_NUM_RE = re.compile(r"(?::\d{2,5}\b|第\s*\d+\s*行|line\s*\d+)", re.I)
PORT_IP_RE = re.compile(r"(?:\b\d{1,3}(?:\.\d{1,3}){3}\b|localhost:\d{2,5}|:\d{4,5}\b)")
NUMBER_RE = re.compile(r"\b\d+(?:\.\d+)?\b")


def scrub_text(s: str) -> str:
    s = SCRUB_USER_RE.sub(r"/\1/<user>", s)
    s = WIN_USER_RE.sub(r"\1<user>", s)
    return s


def normalize_cwd(cwd: str | None) -> str | None:
    if not cwd or not isinstance(cwd, str):
        return None
    s = scrub_text(cwd.strip())
    s = s.replace("\\", "/").rstrip("/")
    return s or None


def parse_iso_ms(ts: Any) -> int | None:
    if ts is None:
        return None
    if isinstance(ts, (int, float)):
        return int(ts if ts > 1e11 else ts * 1000)
    if isinstance(ts, str):
        try:
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            return int(dt.timestamp() * 1000)
        except ValueError:
            return None
    return None


def fmt_iso(ms: int | None) -> str | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def quantiles(vals: list[float | int]) -> dict[str, Any]:
    if not vals:
        return {"n": 0}
    s = sorted(vals)
    n = len(s)
    def pct(p: float) -> float:
        idx = (n - 1) * p
        lo = math.floor(idx)
        hi = math.ceil(idx)
        if lo == hi:
            return float(s[lo])
        return float(s[lo] + (s[hi] - s[lo]) * (idx - lo))
    return {
        "n": n,
        "min": s[0],
        "p25": round(pct(0.25), 2),
        "median": round(pct(0.5), 2),
        "mean": round(statistics.mean(s), 2),
        "p75": round(pct(0.75), 2),
        "p90": round(pct(0.9), 2),
        "p95": round(pct(0.95), 2),
        "max": s[-1],
    }


def match_sensitive(text: str) -> list[str]:
    hits = []
    for name, rx in SENSITIVE_PARTS:
        if rx.search(text):
            hits.append(name)
    return hits


def source_group(harness: str) -> str:
    return "pi-web" if harness == "pi" else "agent-traces"


def extract_raw_metadata(harness: str, raw: bytes) -> dict[str, Any]:
    """Extract session-level cwd/timestamp and per-line node timestamps from raw trace."""
    node_ts: dict[int, int] = {}
    cwds: Counter[str] = Counter()
    session_ts: int | None = None
    session_id: str | None = None
    models: Counter[str] = Counter()

    if harness == "opencode":
        obj = json.loads(raw)
        info = obj.get("info", {})
        session_id = info.get("id")
        c = normalize_cwd(info.get("directory") or info.get("path"))
        if c:
            cwds[c] += 1
        tinfo = info.get("time", {})
        session_ts = parse_iso_ms(tinfo.get("created"))
        if info.get("model", {}).get("id"):
            models[info["model"]["id"]] += 1
        idx = 0
        for msg in obj.get("messages", []):
            minfo = msg.get("info", {})
            mts = parse_iso_ms((minfo.get("time") or {}).get("created") or (minfo.get("time") or {}).get("completed"))
            idx += 1
            if mts is not None:
                node_ts[idx] = mts
            if minfo.get("role") != "user":
                has_ret = any(
                    b.get("type") == "tool" and b.get("state", {}).get("status") in ("completed", "error")
                    for b in msg.get("parts", [])
                )
                if has_ret:
                    idx += 1
                    if mts is not None:
                        node_ts[idx] = mts
        return {
            "session_id": session_id,
            "session_ts": session_ts,
            "cwd": cwds.most_common(1)[0][0] if cwds else None,
            "all_cwds": dict(cwds),
            "node_ts": node_ts,
            "models": dict(models),
        }

    for i, line in enumerate(raw.splitlines(), 1):
        row = json.loads(line)
        ts = parse_iso_ms(row.get("timestamp") or (row.get("message") or {}).get("timestamp"))
        if ts is not None:
            node_ts[i] = ts
            if session_ts is None or ts < session_ts:
                session_ts = ts
        if row.get("type") == "session":
            session_id = row.get("id") or session_id
            ts_hdr = parse_iso_ms(row.get("timestamp"))
            if ts_hdr is not None:
                session_ts = ts_hdr
        if row.get("sessionId") and not session_id:
            session_id = row.get("sessionId")
        c = normalize_cwd(row.get("cwd"))
        if c:
            cwds[c] += 1
        m = row.get("modelId") or (row.get("message") or {}).get("model")
        if isinstance(m, str) and m:
            models[m] += 1

    return {
        "session_id": session_id,
        "session_ts": session_ts,
        "cwd": cwds.most_common(1)[0][0] if cwds else None,
        "all_cwds": dict(cwds),
        "node_ts": node_ts,
        "models": dict(models),
    }


class NodeBridge:
    def __init__(self) -> None:
        self.proc = subprocess.Popen(
            ["node", str(REPLAY_MJS)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            cwd=str(BASE.parents[1]),
        )

    def call(self, payload: dict[str, Any]) -> dict[str, Any]:
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("Node replay bridge terminated unexpectedly")
        return json.loads(line)

    def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        self.proc.wait(timeout=10)


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def diagnose_boundary_turn(turn_data: dict[str, Any]) -> dict[str, Any]:
    """Replicate exact learn.js + policy.js privacy/boundary triggers for one turn."""
    q = turn_data["query"]
    reasons = []
    if len(q) > 8000:
        reasons.append("query_over_8000")
    if OPT_OUT_RE.search(q):
        reasons.append("query_opt_out")
    q_sens = match_sensitive(q)
    if q_sens:
        reasons.extend([f"query:{s}" for s in q_sens])

    calls: dict[str, dict[str, Any]] = {}
    seen_ids: set[str] = set()
    for ev in turn_data["events"]:
        k = ev["kind"]
        if k == "answer":
            ans_sens = match_sensitive(ev.get("text") or "")
            if ans_sens:
                reasons.extend([f"answer:{s}" for s in ans_sens])
        elif k == "call":
            if ev["id"] in calls or len(calls) >= 64:
                reasons.append("call_cap_or_dup")
                break
            calls[ev["id"]] = ev
        elif k == "result":
            cid = ev["id"]
            call = calls.get(cid)
            if not call or call["step"] != ev["step"] or cid in seen_ids:
                continue
            seen_ids.add(cid)
            if call["tool"].startswith("experience_") or not isinstance(ev.get("error"), bool):
                continue
            out_txt = (ev.get("text") or "").strip()
            args_str = call["args"] if isinstance(call["args"], str) else json.dumps(call["args"], ensure_ascii=False)
            if not out_txt or not args_str:
                continue
            a_sens = match_sensitive(args_str)
            o_sens = match_sensitive(out_txt)
            if a_sens:
                reasons.extend([f"tool_args({call['tool']}):{s}" for s in a_sens])
            if o_sens:
                reasons.extend([f"tool_output({call['tool']}):{s}" for s in o_sens])

    dedup = sorted(set(reasons))
    patterns = sorted({r.split(":")[-1] for r in dedup})
    locations = sorted({r.split(":")[0] for r in dedup})
    return {"reasons": dedup, "patterns": patterns, "locations": locations}


def analyze_turn_features(turn_data: dict[str, Any], p01_row: dict[str, Any]) -> dict[str, Any]:
    """Extract deterministic structural & behavioral features of one normalized turn."""
    events = turn_data["events"]
    calls_by_id: dict[str, dict[str, Any]] = {}
    tool_seq: list[dict[str, Any]] = []
    answers: list[str] = []
    steps = set()
    for ev in events:
        steps.add(ev["step"])
        if ev["kind"] == "answer" and ev.get("text"):
            answers.append(ev["text"])
        elif ev["kind"] == "call":
            calls_by_id[ev["id"]] = ev
        elif ev["kind"] == "result":
            c = calls_by_id.get(ev["id"])
            if c:
                args_str = c["args"] if isinstance(c["args"], str) else json.dumps(c["args"], ensure_ascii=False)
                out_txt = ev.get("text") or ""
                ok = not ev["error"]
                cancelled = (not ok) and bool(TRANSIENT_RE.search(out_txt))
                tool_seq.append({
                    "id": ev["id"],
                    "tool": c["tool"],
                    "step": ev["step"],
                    "ok": ok,
                    "cancelled": cancelled,
                    "implicit": bool(ev.get("implicit")),
                    "args_len": len(args_str),
                    "out_len": len(out_txt),
                    "args_str": args_str,
                    "out_txt": out_txt,
                })

    tools_used = Counter(t["tool"] for t in tool_seq)
    n_errors = sum(1 for t in tool_seq if not t["ok"] and not t["cancelled"])
    n_cancelled = sum(1 for t in tool_seq if t["cancelled"])
    n_lookup = sum(1 for t in tool_seq if t["tool"] in LOOKUP_TOOLS)
    n_non_lookup = len(tool_seq) - n_lookup

    # Check changed-arg recovery (exact policy.js rule)
    has_changed_arg_recovery = False
    for err in tool_seq:
        if not err["ok"] and not err["cancelled"]:
            for later in tool_seq:
                if later["ok"] and later["tool"] == err["tool"] and later["step"] > err["step"] and later["args_str"] != err["args_str"]:
                    has_changed_arg_recovery = True
                    break
        if has_changed_arg_recovery:
            break

    # Check any-tool error followed by later success (broader recovery signal)
    has_any_error_then_success = False
    first_err_step = min((t["step"] for t in tool_seq if not t["ok"] and not t["cancelled"]), default=None)
    if first_err_step is not None:
        has_any_error_then_success = any(t["ok"] and t["step"] > first_err_step for t in tool_seq)

    # Check repeated error on same tool
    err_tools = Counter(t["tool"] for t in tool_seq if not t["ok"] and not t["cancelled"])
    has_repeated_error = any(v >= 2 for v in err_tools.values())

    # Check shell/bash exit codes or error-like text inside ok=True tool outputs (crucial for Claude Code implicit status & bash)
    shell_soft_error = False
    soft_err_re = re.compile(r"(?:Exit code [1-9]|command failed|Traceback \(most recent|Error:|ERROR:|FAILED|AssertionError|SyntaxError|TypeError|Permission denied|No such file|HTTP/\d\.\d [45]\d\d|\b40[0134]\b|\b50[0234]\b)", re.I)
    for t in tool_seq:
        if t["ok"] and soft_err_re.search(t["out_txt"][:3000]):
            shell_soft_error = True
            break

    final_answer = answers[-1] if answers else ""
    return {
        "query_len": len(turn_data["query"]),
        "answer_len": len(final_answer),
        "answer_over_4000": len(final_answer) > 4000,
        "num_steps": len(steps),
        "num_tool_calls": len(tool_seq),
        "num_unique_tools": len(tools_used),
        "tools_used": dict(tools_used),
        "n_lookup_calls": n_lookup,
        "n_non_lookup_calls": n_non_lookup,
        "only_lookup_tools": len(tool_seq) > 0 and n_non_lookup == 0,
        "n_errors": n_errors,
        "n_cancelled": n_cancelled,
        "n_implicit": sum(1 for t in tool_seq if t["implicit"]),
        "has_changed_arg_recovery": has_changed_arg_recovery,
        "has_any_error_then_success": has_any_error_then_success,
        "has_repeated_error": has_repeated_error,
        "shell_soft_error_in_ok": shell_soft_error,
        "non_empty_errors": [
            {
                "tool": t["tool"],
                "step": t["step"],
                "args": scrub_text(t["args_str"])[:600],
                "error": scrub_text(t["out_txt"])[:800],
            }
            for t in tool_seq if not t["ok"] and not t["cancelled"] and t["out_txt"].strip() and t["args_str"].strip()
        ],
    }


def scan_item_leakage(item: dict[str, Any]) -> dict[str, Any]:
    """Automated heuristic scan for instance/answer leakage in an extracted experience."""
    fields = {
        "title": item.get("title", ""),
        "when": item.get("when", ""),
        "steps": "\n".join(item.get("content", [])),
        "checks": "\n".join(item.get("checks", [])),
        "unless": "\n".join(item.get("unless", [])),
        "expectedEffect": item.get("expectedEffect", ""),
    }
    core_text = "\n".join([fields["title"], fields["when"], fields["steps"], fields["checks"]])
    path_hits = sorted(set(PATH_LEAK_RE.findall(core_text)))
    url_hits = sorted(set(URL_LEAK_RE.findall(core_text)))
    hash_hits = sorted(set(HASH_UUID_RE.findall(core_text)))
    line_hits = sorted(set(LINE_NUM_RE.findall(core_text)))
    port_ip_hits = sorted(set(PORT_IP_RE.findall(core_text)))
    # Filter out benign numbers like step counts or HTTP status classes? Keep raw count + sample
    nums = NUMBER_RE.findall(core_text)

    return {
        "has_file_or_path": len(path_hits) > 0,
        "path_hits": path_hits[:10],
        "has_url": len(url_hits) > 0,
        "url_hits": url_hits[:5],
        "has_hash_or_uuid": len(hash_hits) > 0,
        "hash_hits": hash_hits[:5],
        "has_line_number": len(line_hits) > 0,
        "line_hits": line_hits[:5],
        "has_ip_or_port": len(port_ip_hits) > 0,
        "port_ip_hits": port_ip_hits[:5],
        "number_count": len(nums),
        "any_concrete_artifact": bool(path_hits or url_hits or hash_hits or line_hits or port_ip_hits),
        "step_count": len(item.get("content", [])),
        "check_count": len(item.get("checks", [])),
        "unless_count": len(item.get("unless", [])),
        "total_chars": sum(len(v) for v in fields.values()),
    }


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if not inter:
        return 0.0
    return inter / len(a | b)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bridge = NodeBridge()
    try:
        run_all(bridge)
    finally:
        bridge.close()


def run_all(bridge: NodeBridge) -> None:
    # =========================================================================
    # 0. DATA INTEGRITY & EXPERIMENT VALIDITY CHECK
    # =========================================================================
    frozen_dir = BASELINE_LAB / "frozen"
    live_dir = BASELINE_LAB / "live"
    baseline_meta = json.loads((BASELINE_LAB / "baseline.json").read_text())
    p01_summary = json.loads((P01_LAB / "summary.json").read_text())
    live_summary = json.loads((live_dir / "summary.json").read_text())
    live_comp = json.loads((live_dir / "comparison-386.json").read_text())
    plan_386 = json.loads((BASELINE_LAB / "plan.json").read_text())
    manifest = json.loads((frozen_dir / "manifest.json").read_text())
    anomalies_p01 = json.loads((frozen_dir / "anomalies.json").read_text())

    # Verify frozen hashes and source file hashes
    frozen_hash_ok = {}
    for fname, exp_hash in baseline_meta["sha256"].items():
        actual = sha256((frozen_dir / fname).read_bytes()).hexdigest()
        frozen_hash_ok[fname] = (actual == exp_hash)

    source_hash_ok = 0
    source_hash_mismatch = []
    manifest_by_sid = {}
    raw_meta_by_sid = {}
    turns_by_sid: dict[str, dict[str, Any]] = {}
    paths_by_sid: dict[str, list[tuple[str, ...]]] = {}
    rejected_by_sid: dict[str, dict[str, str]] = {}

    for entry in manifest:
        sid = entry["source"]
        manifest_by_sid[sid] = entry
        fpath = traces.DATA / entry["file"]
        raw = fpath.read_bytes()
        if sha256(raw).hexdigest() == sid:
            source_hash_ok += 1
        else:
            source_hash_mismatch.append(sid)
        if entry["harness"] == "cursor":
            raw_meta_by_sid[sid] = {"session_id": None, "session_ts": None, "cwd": None, "all_cwds": {}, "node_ts": {}, "models": {}}
            turns_by_sid[sid] = {}
            paths_by_sid[sid] = []
            rejected_by_sid[sid] = {}
            continue
        raw_meta_by_sid[sid] = extract_raw_metadata(entry["harness"], raw)
        nodes, parents = traces.graph(entry["harness"], raw)
        turns, paths, rejected = traces.normalize(nodes, parents)
        turns_by_sid[sid] = turns
        paths_by_sid[sid] = paths
        rejected_by_sid[sid] = rejected

    # Load all 585 P01 turns
    p01_rows: list[dict[str, Any]] = []
    with (frozen_dir / "turns.jsonl").open() as fh:
        for line in fh:
            p01_rows.append(json.loads(line))
    p01_by_key = {f"{r['source']}-{r['node']}": r for r in p01_rows}

    # Load all 386 live folders & verify hashes / cross-checks
    plan_keys: list[str] = plan_386["keys"]
    live_records: dict[str, dict[str, Any]] = {}
    live_inputs: dict[str, dict[str, Any]] = {}
    live_responses: dict[str, dict[str, Any]] = {}
    live_failures: dict[str, dict[str, Any]] = {}
    live_http: dict[str, dict[str, Any]] = {}
    input_hash_mismatches = []

    for key in plan_keys:
        folder = live_dir / key
        res = json.loads((folder / "result.json").read_text())
        inp = json.loads((folder / "input.json").read_text())
        actual_hash = sha256(json.dumps(inp, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
        if actual_hash != res["input_hash"]:
            input_hash_mismatches.append(key)
        live_records[key] = res
        live_inputs[key] = inp
        if (folder / "response.json").exists():
            live_responses[key] = json.loads((folder / "response.json").read_text())
        if (folder / "failure.json").exists():
            live_failures[key] = json.loads((folder / "failure.json").read_text())
        if (folder / "http.json").exists():
            live_http[key] = json.loads((folder / "http.json").read_text())

    # Cross-check claimed statistics
    recomputed_decisions = Counter(r["decision"] for r in live_records.values())
    recomputed_writes = Counter(r["applied"] for r in live_records.values())
    recomputed_tiers = Counter(r["trust"] for r in live_records.values() if r.get("trust"))
    recomputed_tokens = sum(r["usage"].get("total_tokens") or 0 for r in live_records.values())
    recomputed_missing_usage = sum(not isinstance(r["usage"].get("total_tokens"), int) for r in live_records.values())
    recomputed_existing_ctx = sum(bool(r["existing"]) for r in live_records.values())
    recomputed_proposed = sum(1 for r in live_records.values() if r["decision"] in ("add", "merge", "supersede"))
    recomputed_written = sum(1 for r in live_records.values() if r["applied"] in ("add", "merge", "supersede"))
    recomputed_proposed_not_written = sum(
        1 for r in live_records.values()
        if r["decision"] in ("add", "merge", "supersede") and r["applied"] == "none"
    )

    # Check timestamps and CWDs across sessions
    cwd_sessions: dict[str, list[str]] = defaultdict(list)
    ts_by_source_group: dict[str, list[int]] = defaultdict(list)
    harness_models: dict[str, Counter[str]] = defaultdict(Counter)
    for entry in manifest:
        sid = entry["source"]
        meta = raw_meta_by_sid[sid]
        sg = source_group(entry["harness"])
        if meta["cwd"]:
            cwd_sessions[meta["cwd"]].append(sid)
        if meta["session_ts"] is not None:
            ts_by_source_group[sg].append(meta["session_ts"])
        for m, c in meta["models"].items():
            harness_models[entry["harness"]][m] += c

    multi_session_cwds = {k: len(v) for k, v in cwd_sessions.items() if len(v) >= 2}

    # Check duplicate turns / queries across 585 turns
    qhash_counts = Counter(r["query_hash"] for r in p01_rows)
    thash_counts = Counter(r["turn_hash"] for r in p01_rows)

    integrity = {
        "frozen_hashes_all_match": all(frozen_hash_ok.values()),
        "frozen_hash_checks": frozen_hash_ok,
        "source_files_total": len(manifest),
        "source_hashes_verified": source_hash_ok,
        "source_hash_mismatches": source_hash_mismatch,
        "sessions_with_valid_turns": len({r["source"] for r in p01_rows}),
        "sessions_with_triggers": len({k.split("-")[0] for k in plan_keys}),
        "total_turns": len(p01_rows),
        "total_triggers": len(plan_keys),
        "live_input_hash_mismatches": input_hash_mismatches,
        "recomputed_vs_reported": {
            "decisions": dict(recomputed_decisions),
            "decisions_match_summary": dict(recomputed_decisions) == live_summary["decisions"],
            "writes": dict(recomputed_writes),
            "writes_match_summary": dict(recomputed_writes) == live_summary["written"],
            "tiers": dict(recomputed_tiers),
            "tiers_match_summary": dict(recomputed_tiers) == live_summary["tiers"],
            "responses_count": len(live_responses),
            "proposed_write_count": recomputed_proposed,
            "actual_write_count": recomputed_written,
            "proposed_but_not_written": recomputed_proposed_not_written,
            "total_known_tokens": recomputed_tokens,
            "tokens_match_summary": recomputed_tokens == live_summary["tokens"],
            "missing_usage": recomputed_missing_usage,
            "existing_context_calls": recomputed_existing_ctx,
        },
        "data_validity_caveats": {
            "excluded_turns_total": len(anomalies_p01),
            "excluded_reasons": dict(Counter(a["reason"] for a in anomalies_p01)),
            "cursor_excluded_files": sum(1 for m in manifest if m["harness"] == "cursor"),
            "claude_implicit_status_pairs": p01_summary["claude_code"]["implicit_status_pairs"],
            "claude_total_pairs": p01_summary["claude_code"]["pairs"],
            "claude_implicit_ratio": round(p01_summary["claude_code"]["implicit_status_pairs"] / max(1, p01_summary["claude_code"]["pairs"]), 4),
            "duplicate_queries": sum(v - 1 for v in qhash_counts.values() if v > 1),
            "distinct_queries": len(qhash_counts),
            "duplicate_turns": sum(v - 1 for v in thash_counts.values() if v > 1),
            "distinct_turns": len(thash_counts),
            "branching_sessions": sum(1 for m in manifest if m.get("paths", 0) > 1),
            "total_paths": sum(m.get("paths", 0) for m in manifest),
            "over_64_call_cap_turns": p01_summary["total"]["over_call_cap"],
            "over_64_call_cap_pairs": p01_summary["total"]["overflow_pairs"],
            "total_pairs": p01_summary["total"]["pairs"],
        },
        "temporal_and_workspace_coverage": {
            "pi-web_time_range": [fmt_iso(min(ts_by_source_group["pi-web"])), fmt_iso(max(ts_by_source_group["pi-web"]))],
            "agent-traces_time_range": [fmt_iso(min(ts_by_source_group["agent-traces"])), fmt_iso(max(ts_by_source_group["agent-traces"]))],
            "distinct_cwds": len(cwd_sessions),
            "multi_session_cwds_count": len(multi_session_cwds),
            "multi_session_cwds": dict(sorted(multi_session_cwds.items(), key=lambda x: -x[1])),
            "all_cwd_session_counts": dict(sorted(((k, len(v)) for k, v in cwd_sessions.items()), key=lambda x: -x[1])),
            "original_agent_models_by_harness": {h: dict(c.most_common(10)) for h, c in harness_models.items()},
        },
    }
    save_json(OUT_DIR / "integrity.json", integrity)

    # =========================================================================
    # BUILD ENRICHED TURN TABLE (ALL 585 TURNS) + BRANCH CONTEXT
    # =========================================================================
    # Compute each turn's position in path, whether it had a previous valid turn, timestamp, etc.
    turn_meta: dict[str, dict[str, Any]] = {}
    for entry in manifest:
        sid = entry["source"]
        if entry["harness"] == "cursor":
            continue
        turns = turns_by_sid[sid]
        paths = paths_by_sid[sid]
        rmeta = raw_meta_by_sid[sid]
        node_ts = rmeta["node_ts"]
        sess_ts = rmeta["session_ts"]
        for p_idx, path in enumerate(paths):
            for pos, node_k in enumerate(path):
                t = turns.get(node_k)
                if not t or not t.get("query"):
                    continue
                key = f"{sid}-{node_k}"
                if key in turn_meta:
                    # Keep track of how many paths pass through this turn
                    turn_meta[key]["path_count"] += 1
                    continue
                p01_row = p01_by_key[key]
                feats = analyze_turn_features(t, p01_row)
                has_prev_valid = pos > 0 and bool(turns.get(path[pos - 1], {}).get("query"))
                prev_query = turns[path[pos - 1]]["query"] if has_prev_valid else None
                end_node = int(node_k)
                # Find turn start node timestamp (walk back or approximate from node_ts)
                end_ts = node_ts.get(end_node) or sess_ts
                start_ts = end_ts
                # Estimate start_ts from earlier lines if present
                for probe in range(end_node - 1, max(0, end_node - 200), -1):
                    if probe in node_ts and node_ts[probe] <= (end_ts or 10**18):
                        start_ts = node_ts[probe]
                        break
                turn_meta[key] = {
                    "key": key,
                    "source": sid,
                    "file": entry["file"],
                    "harness": entry["harness"],
                    "source_group": source_group(entry["harness"]),
                    "cwd": rmeta["cwd"],
                    "node": end_node,
                    "path_pos": pos + 1,  # 1-indexed turn slot in path
                    "path_len": len(path),
                    "path_count": 1,
                    "has_prev_valid": has_prev_valid,
                    "prev_query_preview": scrub_text(prev_query)[:200] if prev_query else None,
                    "start_ts": start_ts,
                    "end_ts": end_ts,
                    "query_hash": p01_row["query_hash"],
                    "turn_hash": p01_row["turn_hash"],
                    "triggered": bool(p01_row["default"]["requests"]),
                    "route": p01_row["default"]["route"],
                    "broad_triggered": bool(p01_row["broad"]["requests"]),
                    "broad_route": p01_row["broad"]["route"],
                    "p01_default": p01_row["default"],
                    "query_scrubbed": scrub_text(t["query"]),
                    **feats,
                }

    assert len(turn_meta) == 585, f"Expected 585 turns, got {len(turn_meta)}"

    # Pre-tokenize all 585 queries using frozen retrieval tokenizer (for near-duplicate & P4 checks)
    query_tokens_by_key: dict[str, set[str]] = {}
    for key, tm in turn_meta.items():
        toks = bridge.call({"cmd": "tokenize", "text": tm["query_scrubbed"]})["tokens"]
        query_tokens_by_key[key] = set(toks)

    # =========================================================================
    # P1. AUTONOMOUS TRIGGER MECHANISM DIAGNOSIS (ALL 585 TURNS)
    # =========================================================================
    route_breakdown: dict[str, Any] = {}
    by_route: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for tm in turn_meta.values():
        by_route[tm["route"]].append(tm)

    for route, items in sorted(by_route.items(), key=lambda x: -len(x[1])):
        live_decs = Counter(
            live_records[it["key"]]["decision"] for it in items if it["key"] in live_records
        )
        live_writes = Counter(
            live_records[it["key"]]["applied"] for it in items if it["key"] in live_records
        )
        route_breakdown[route] = {
            "count": len(items),
            "pct_of_585": round(100 * len(items) / 585, 2),
            "by_source_group": dict(Counter(it["source_group"] for it in items)),
            "by_harness": dict(Counter(it["harness"] for it in items)),
            "tool_calls": quantiles([it["num_tool_calls"] for it in items]),
            "query_len": quantiles([it["query_len"] for it in items]),
            "answer_len": quantiles([it["answer_len"] for it in items]),
            "path_pos": quantiles([it["path_pos"] for it in items]),
            "turns_with_errors": sum(it["n_errors"] > 0 for it in items),
            "turns_with_changed_arg_recovery": sum(it["has_changed_arg_recovery"] for it in items),
            "turns_with_any_err_then_success": sum(it["has_any_error_then_success"] for it in items),
            "turns_with_repeated_error": sum(it["has_repeated_error"] for it in items),
            "turns_with_shell_soft_error": sum(it["shell_soft_error_in_ok"] for it in items),
            "turns_only_lookup_tools": sum(it["only_lookup_tools"] for it in items),
            "turns_answer_over_4000": sum(it["answer_over_4000"] for it in items),
            "live_decisions": dict(live_decs),
            "live_writes": dict(live_writes),
        }

    # Decompose the 40 boundary turns
    boundary_details = []
    boundary_pattern_counts = Counter()
    boundary_location_counts = Counter()
    for tm in by_route["boundary"]:
        t = turns_by_sid[tm["source"]][str(tm["node"])]
        diag = diagnose_boundary_turn(t)
        for p in diag["patterns"]:
            boundary_pattern_counts[p] += 1
        for loc in diag["locations"]:
            boundary_location_counts[loc] += 1
        boundary_details.append({
            "key": tm["key"],
            "source_group": tm["source_group"],
            "harness": tm["harness"],
            "num_tool_calls": tm["num_tool_calls"],
            "n_errors": tm["n_errors"],
            "has_changed_arg_recovery": tm["has_changed_arg_recovery"],
            "patterns": diag["patterns"],
            "locations": diag["locations"],
            "reasons": diag["reasons"],
            "query_preview": tm["query_scrubbed"][:180],
        })

    # Analyze budget-skipped 127 turns vs triggered 386 turns on objective complexity/error signals
    # Analyze tool-call count buckets & position buckets & source biases
    def bucket_stats(predicate_fn) -> dict[str, Any]:
        sub = [tm for tm in turn_meta.values() if predicate_fn(tm)]
        trig = [tm for tm in sub if tm["triggered"]]
        skips = [tm for tm in trig if live_records[tm["key"]]["decision"] == "skip"]
        writes = [tm for tm in trig if live_records[tm["key"]]["applied"] != "none"]
        return {
            "total": len(sub),
            "triggered": len(trig),
            "trigger_rate": round(len(trig) / len(sub), 4) if sub else 0.0,
            "routes": dict(Counter(tm["route"] for tm in sub)),
            "live_skip_of_triggered": len(skips),
            "live_skip_rate_of_triggered": round(len(skips) / len(trig), 4) if trig else 0.0,
            "live_written_of_triggered": len(writes),
            "live_write_rate_of_triggered": round(len(writes) / len(trig), 4) if trig else 0.0,
        }

    tool_buckets = {
        "0_tools": bucket_stats(lambda tm: tm["num_tool_calls"] == 0),
        "1_tool": bucket_stats(lambda tm: tm["num_tool_calls"] == 1),
        "2_to_5_tools": bucket_stats(lambda tm: 2 <= tm["num_tool_calls"] <= 5),
        "6_to_15_tools": bucket_stats(lambda tm: 6 <= tm["num_tool_calls"] <= 15),
        "16_to_64_tools": bucket_stats(lambda tm: 16 <= tm["num_tool_calls"] <= 64),
        "over_64_tools": bucket_stats(lambda tm: tm["num_tool_calls"] > 64),
    }
    pos_buckets = {
        "turn_1": bucket_stats(lambda tm: tm["path_pos"] == 1),
        "turn_2_3": bucket_stats(lambda tm: 2 <= tm["path_pos"] <= 3),
        "turn_4_6": bucket_stats(lambda tm: 4 <= tm["path_pos"] <= 6),
        "turn_7_12": bucket_stats(lambda tm: 7 <= tm["path_pos"] <= 12),
        "turn_13_plus": bucket_stats(lambda tm: tm["path_pos"] >= 13),
    }
    signal_buckets = {
        "has_tool_error": bucket_stats(lambda tm: tm["n_errors"] > 0),
        "no_tool_error": bucket_stats(lambda tm: tm["n_errors"] == 0),
        "changed_arg_recovery": bucket_stats(lambda tm: tm["has_changed_arg_recovery"]),
        "repeated_error": bucket_stats(lambda tm: tm["has_repeated_error"]),
        "only_lookup_tools": bucket_stats(lambda tm: tm["only_lookup_tools"]),
        "has_non_lookup_tools": bucket_stats(lambda tm: tm["n_non_lookup_calls"] > 0),
        "single_lookup_turn1": bucket_stats(lambda tm: tm["num_tool_calls"] == 1 and tm["only_lookup_tools"] and not tm["has_prev_valid"]),
        "single_lookup_turn2plus": bucket_stats(lambda tm: tm["num_tool_calls"] == 1 and tm["only_lookup_tools"] and tm["has_prev_valid"]),
        "followup_short_query_lt30": bucket_stats(lambda tm: tm["num_tool_calls"] == 0 and tm["has_prev_valid"] and tm["query_len"] < 30),
        "pi-web": bucket_stats(lambda tm: tm["source_group"] == "pi-web"),
        "agent-traces": bucket_stats(lambda tm: tm["source_group"] == "agent-traces"),
    }

    # Tool-type trigger & yield distribution (across turns that invoked tool X)
    all_tool_names = Counter()
    for tm in turn_meta.values():
        for tname in tm["tools_used"]:
            all_tool_names[tname] += 1
    top_tool_stats = {}
    for tname, cnt in all_tool_names.most_common(20):
        top_tool_stats[tname] = bucket_stats(lambda tm, tn=tname: tn in tm["tools_used"])

    # Conserve=false diff (the 6 turns that flipped)
    conserve_flips = [
        {
            "key": tm["key"],
            "source_group": tm["source_group"],
            "default_route": tm["route"],
            "broad_route": tm["broad_route"],
            "num_tool_calls": tm["num_tool_calls"],
            "tools_used": tm["tools_used"],
            "query_preview": tm["query_scrubbed"][:150],
        }
        for tm in turn_meta.values()
        if tm["triggered"] != tm["broad_triggered"]
    ]

    p1_stats = {
        "total_turns": 585,
        "triggered_turns": sum(tm["triggered"] for tm in turn_meta.values()),
        "non_triggered_turns": sum(not tm["triggered"] for tm in turn_meta.values()),
        "trigger_rate": round(sum(tm["triggered"] for tm in turn_meta.values()) / 585, 4),
        "route_breakdown": route_breakdown,
        "boundary_decomposition": {
            "total": len(boundary_details),
            "pattern_counts": dict(boundary_pattern_counts.most_common()),
            "location_counts": dict(boundary_location_counts.most_common()),
            "items": boundary_details,
        },
        "tool_count_buckets": tool_buckets,
        "position_buckets": pos_buckets,
        "signal_buckets": signal_buckets,
        "top_tools": top_tool_stats,
        "conserve_flips": conserve_flips,
    }
    save_json(OUT_DIR / "p1_trigger_stats.json", p1_stats)

    # =========================================================================
    # P2. EXTRACTION FUNNEL, REJECTION REPLAY, TRUNCATION, ERRORS, SKIPS
    # =========================================================================
    # Reconstruct prior_store for every triggered key by walking each path in baseline order
    prior_store_by_key: dict[str, list[dict[str, Any]]] = {}
    for entry in manifest:
        sid = entry["source"]
        if entry["harness"] == "cursor":
            continue
        for path in paths_by_sid[sid]:
            cur_store: list[dict[str, Any]] = []
            for node_k in path:
                key = f"{sid}-{node_k}"
                if key in live_records:
                    if key not in prior_store_by_key:
                        prior_store_by_key[key] = cur_store
                    cur_store = live_records[key]["store"]

    # Replay validation on ALL 386 triggered calls
    validation_replay: dict[str, dict[str, Any]] = {}
    replay_mismatches = []
    rejected_48_records = []

    for key in plan_keys:
        res = live_records[key]
        inp = live_inputs[key]
        packet = json.loads(inp["messages"][1]["content"])
        existing_ids = [e["id"] for e in packet.get("existing", [])]
        resp = live_responses.get(key)
        dec = res["decision"]
        applied = res["applied"]

        if resp and dec in ("skip", "add", "merge", "supersede", "invalid"):
            diag = bridge.call({
                "cmd": "diagnose_validation",
                "packet": packet,
                "rawContent": resp.get("content", ""),
                "existingIds": existing_ids,
                "priorStore": prior_store_by_key.get(key, []),
                "workspaceId": key.split("-")[0],
                "nowMs": parse_iso_ms("2026-12-30T12:00:00Z"),
            })
            validation_replay[key] = diag
            expected_applied = (diag["stage"] == "passed_all")
            actual_applied = (applied != "none")
            if dec != "skip" and expected_applied != actual_applied:
                replay_mismatches.append({
                    "key": key,
                    "decision": dec,
                    "actual_applied": applied,
                    "replayed_stage": diag["stage"],
                    "replayed_reason": diag["primaryReason"],
                    "warning": res.get("warning"),
                })

            if dec in ("add", "merge", "supersede") and applied == "none":
                tm = turn_meta[key]
                rejected_48_records.append({
                    "key": key,
                    "source_group": tm["source_group"],
                    "harness": tm["harness"],
                    "route": res["route"],
                    "decision": dec,
                    "proposed_kind": diag.get("kind"),
                    "stage": diag["stage"],
                    "primary_reason": diag["primaryReason"],
                    "all_reasons": diag["allReasons"],
                    "sensitive_hits": diag["sensitiveHits"],
                    "duplicate_match_id": diag["duplicateMatchId"],
                    "details": diag["details"],
                    "warning": res.get("warning"),
                    "existing_count": res["existing"],
                    "evidence_summary": [
                        {
                            "id": e["id"],
                            "tool": e.get("tool"),
                            "ok": e.get("ok"),
                            "truncated": e.get("truncated"),
                            "out_len": len(e.get("output", e.get("text", ""))),
                        }
                        for e in packet.get("evidence", [])
                    ],
                    "parsed": diag.get("parsed"),
                    "query_preview": tm["query_scrubbed"][:300],
                    "n_errors_in_turn": tm["n_errors"],
                    "n_implicit_in_turn": tm["n_implicit"],
                })

    rejected_reason_counts = Counter(r["primary_reason"] for r in rejected_48_records)
    rejected_stage_counts = Counter(r["stage"] for r in rejected_48_records)
    rejected_by_source = Counter((r["source_group"], r["primary_reason"]) for r in rejected_48_records)
    rejected_by_kind = Counter((r["proposed_kind"], r["primary_reason"]) for r in rejected_48_records)

    # 50 Truncated cases deep statistical analysis
    def call_metrics(key: str) -> dict[str, Any]:
        res = live_records[key]
        inp = live_inputs[key]
        resp = live_responses.get(key, {})
        packet = json.loads(inp["messages"][1]["content"])
        sys_txt = inp["messages"][0]["content"]
        usr_txt = inp["messages"][1]["content"]
        usage = res.get("usage") or {}
        comp_det = usage.get("completion_tokens_details") or {}
        ev_list = packet.get("evidence", [])
        tool_ev = [e for e in ev_list if "tool" in e]
        tm = turn_meta[key]
        content = resp.get("content") or ""
        comp_tok = usage.get("completion_tokens")
        reas_tok = comp_det.get("reasoning_tokens")
        vis_tok = (comp_tok - reas_tok) if isinstance(comp_tok, int) and isinstance(reas_tok, int) else None
        return {
            "key": key,
            "source_group": tm["source_group"],
            "harness": tm["harness"],
            "decision": res["decision"],
            "applied": res["applied"],
            "route": res["route"],
            "max_tokens": inp.get("max_tokens"),
            "input_chars": len(sys_txt) + len(usr_txt),
            "user_chars": len(usr_txt),
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": comp_tok,
            "reasoning_tokens": reas_tok,
            "visible_tokens": vis_tok,
            "reasoning_share": round(reas_tok / comp_tok, 4) if isinstance(comp_tok, int) and comp_tok > 0 and isinstance(reas_tok, int) else None,
            "total_tokens": usage.get("total_tokens"),
            "elapsed_ms": res["elapsed_ms"],
            "existing_count": res["existing"],
            "tool_ev_count": len(tool_ev),
            "truncated_ev_count": sum(1 for e in tool_ev if e.get("truncated")),
            "omitted_ev_count": packet.get("omitted", 0),
            "turn_tool_calls": tm["num_tool_calls"],
            "turn_steps": tm["num_steps"],
            "turn_errors": tm["n_errors"],
            "content_chars": len(content),
            "content_preview": content[:240],
        }

    all_call_metrics = [call_metrics(k) for k in plan_keys]
    trunc_metrics = [m for m in all_call_metrics if m["decision"] == "truncated"]
    nontrunc_resp_metrics = [m for m in all_call_metrics if m["decision"] not in ("truncated", "http_400", "disconnected")]

    def summarize_group_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "n": len(rows),
            "by_source_group": dict(Counter(r["source_group"] for r in rows)),
            "by_route": dict(Counter(r["route"] for r in rows)),
            "input_chars": quantiles([r["input_chars"] for r in rows]),
            "prompt_tokens": quantiles([r["prompt_tokens"] for r in rows if isinstance(r["prompt_tokens"], int)]),
            "completion_tokens": quantiles([r["completion_tokens"] for r in rows if isinstance(r["completion_tokens"], int)]),
            "reasoning_tokens": quantiles([r["reasoning_tokens"] for r in rows if isinstance(r["reasoning_tokens"], int)]),
            "visible_tokens": quantiles([r["visible_tokens"] for r in rows if isinstance(r["visible_tokens"], int)]),
            "reasoning_share": quantiles([r["reasoning_share"] for r in rows if r["reasoning_share"] is not None]),
            "tool_ev_count": quantiles([r["tool_ev_count"] for r in rows]),
            "truncated_ev_count": quantiles([r["truncated_ev_count"] for r in rows]),
            "omitted_ev_count": quantiles([r["omitted_ev_count"] for r in rows]),
            "turn_tool_calls": quantiles([r["turn_tool_calls"] for r in rows]),
            "turn_errors": quantiles([r["turn_errors"] for r in rows]),
            "existing_count_nonzero": sum(r["existing_count"] > 0 for r in rows),
            "existing_count_dist": dict(Counter(r["existing_count"] for r in rows)),
            "content_chars": quantiles([r["content_chars"] for r in rows]),
            "zero_visible_content_count": sum(r["content_chars"] == 0 for r in rows),
            "elapsed_ms": quantiles([r["elapsed_ms"] for r in rows]),
        }

    # Check truncation rate by input size buckets, existing_count, tool_ev_count, route, error presence
    def trunc_rate_table(rows: list[dict[str, Any]], key_fn) -> dict[str, Any]:
        groups = defaultdict(list)
        for r in rows:
            groups[key_fn(r)].append(r)
        out = {}
        for g, items in sorted(groups.items(), key=lambda x: str(x[0])):
            t = sum(1 for it in items if it["decision"] == "truncated")
            out[str(g)] = {"n": len(items), "truncated": t, "rate": round(t / len(items), 4) if items else 0.0}
        return out

    resp_rows = [m for m in all_call_metrics if m["decision"] not in ("http_400", "disconnected")]
    trunc_partial_actions = Counter()
    for m in trunc_metrics:
        c = m["content_preview"].strip()
        if not c:
            trunc_partial_actions["empty_output_all_reasoning"] += 1
        elif '"action":"add"' in c or '"action": "add"' in c:
            trunc_partial_actions["partial_add"] += 1
        elif '"action":"merge"' in c or '"action": "merge"' in c:
            trunc_partial_actions["partial_merge"] += 1
        elif '"action":"supersede"' in c or '"action": "supersede"' in c:
            trunc_partial_actions["partial_supersede"] += 1
        elif '"action":"skip"' in c or '"action": "skip"' in c:
            trunc_partial_actions["partial_skip"] += 1
        else:
            trunc_partial_actions["partial_other_prefix"] += 1

    # Inspect 7 http_400, 1 disconnected, 3 invalid
    infra_and_invalid = {"http_400": [], "disconnected": [], "invalid": []}
    for key in plan_keys:
        res = live_records[key]
        dec = res["decision"]
        if dec not in infra_and_invalid:
            continue
        inp = live_inputs[key]
        usr_txt = inp["messages"][1]["content"]
        packet = json.loads(usr_txt)
        tm = turn_meta[key]
        # Check unusual characters (surrogates, control chars, NUL, size)
        ctrl_chars = sum(1 for ch in usr_txt if ord(ch) < 32 and ch not in "\n\r\t")
        non_bmp = sum(1 for ch in usr_txt if ord(ch) > 0xFFFF)
        rec = {
            "key": key,
            "source_group": tm["source_group"],
            "harness": tm["harness"],
            "file": tm["file"],
            "route": res["route"],
            "elapsed_ms": res["elapsed_ms"],
            "input_chars": len(inp["messages"][0]["content"]) + len(usr_txt),
            "input_bytes": len(json.dumps(inp, ensure_ascii=False).encode("utf-8")),
            "existing_count": res["existing"],
            "tool_ev_count": sum(1 for e in packet["evidence"] if "tool" in e),
            "ctrl_char_count": ctrl_chars,
            "non_bmp_char_count": non_bmp,
            "failure": live_failures.get(key),
            "http": live_http.get(key),
            "query_preview": tm["query_scrubbed"][:250],
            "tools_in_evidence": [e.get("tool") for e in packet["evidence"] if "tool" in e],
        }
        if dec == "invalid":
            resp = live_responses.get(key, {})
            rec["finish"] = resp.get("finish")
            rec["usage"] = resp.get("usage")
            rec["raw_content"] = resp.get("content")
            rec["replay"] = validation_replay.get(key)
        infra_and_invalid[dec].append(rec)

    # Analyze 135 model skips
    skip_rows = []
    for key in plan_keys:
        res = live_records[key]
        if res["decision"] != "skip":
            continue
        tm = turn_meta[key]
        resp = live_responses.get(key, {})
        reason = ""
        try:
            raw_c = (resp.get("content") or "").strip()
            if raw_c.startswith("```"):
                raw_c = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_c, flags=re.I).strip()
            reason = json.loads(raw_c).get("reason", "")
        except Exception:
            reason = "(parse_failed)"
        skip_rows.append({
            "key": key,
            "source_group": tm["source_group"],
            "harness": tm["harness"],
            "route": res["route"],
            "existing_count": res["existing"],
            "num_tool_calls": tm["num_tool_calls"],
            "n_errors": tm["n_errors"],
            "has_changed_arg_recovery": tm["has_changed_arg_recovery"],
            "has_any_error_then_success": tm["has_any_error_then_success"],
            "only_lookup_tools": tm["only_lookup_tools"],
            "shell_soft_error": tm["shell_soft_error_in_ok"],
            "model_skip_reason": reason,
            "query_preview": tm["query_scrubbed"][:220],
        })

    # Categorize skip reasons loosely by keywords just for overview (clearly labeled as lexical grouping)
    skip_stats = {
        "total": len(skip_rows),
        "by_source_group": dict(Counter(r["source_group"] for r in skip_rows)),
        "by_route": dict(Counter(r["route"] for r in skip_rows)),
        "with_errors": sum(r["n_errors"] > 0 for r in skip_rows),
        "with_changed_arg_recovery": sum(r["has_changed_arg_recovery"] for r in skip_rows),
        "with_any_err_then_success": sum(r["has_any_error_then_success"] for r in skip_rows),
        "with_only_lookup_tools": sum(r["only_lookup_tools"] for r in skip_rows),
        "with_shell_soft_error": sum(r["shell_soft_error"] for r in skip_rows),
        "with_existing_context": sum(r["existing_count"] > 0 for r in skip_rows),
        "tool_calls": quantiles([r["num_tool_calls"] for r in skip_rows]),
        "sample_reasons_top": [
            {"key": r["key"], "route": r["route"], "n_errors": r["n_errors"], "reason": r["model_skip_reason"]}
            for r in skip_rows[:30]
        ],
    }

    # Source comparison table (pi-web vs agent-traces)
    def source_summary(sg: str) -> dict[str, Any]:
        all_t = [tm for tm in turn_meta.values() if tm["source_group"] == sg]
        trig_t = [tm for tm in all_t if tm["triggered"]]
        recs = [live_records[tm["key"]] for tm in trig_t]
        decs = Counter(r["decision"] for r in recs)
        wrs = Counter(r["applied"] for r in recs)
        tiers = Counter(r["trust"] for r in recs if r.get("trust"))
        prop = sum(decs[d] for d in ("add", "merge", "supersede"))
        writ = sum(wrs[w] for w in ("add", "merge", "supersede"))
        resp_n = sum(1 for tm in trig_t if tm["key"] in live_responses)
        tokens = sum(r["usage"].get("total_tokens") or 0 for r in recs)
        ms = sum(r["elapsed_ms"] for r in recs)
        return {
            "sessions": len({tm["source"] for tm in all_t}),
            "turns": len(all_t),
            "triggered": len(trig_t),
            "trigger_rate": round(len(trig_t) / len(all_t), 4),
            "routes": dict(Counter(tm["route"] for tm in all_t)),
            "responses": resp_n,
            "decisions": dict(decs),
            "proposed": prop,
            "written_total": writ,
            "writes": dict(wrs),
            "tiers": dict(tiers),
            "existing_context": sum(bool(r["existing"]) for r in recs),
            "write_yield_of_triggered": round(writ / len(trig_t), 4),
            "write_yield_of_responses": round(writ / resp_n, 4) if resp_n else 0.0,
            "write_yield_of_proposed": round(writ / prop, 4) if prop else 0.0,
            "skip_rate_of_responses": round(decs["skip"] / resp_n, 4) if resp_n else 0.0,
            "trunc_rate_of_responses": round(decs["truncated"] / resp_n, 4) if resp_n else 0.0,
            "known_tokens": tokens,
            "tokens_per_written_item": round(tokens / writ, 1) if writ else None,
            "call_ms": ms,
            "tool_calls_per_turn": quantiles([tm["num_tool_calls"] for tm in all_t]),
            "error_turn_rate": round(sum(tm["n_errors"] > 0 for tm in all_t) / len(all_t), 4),
        }

    p2_funnel = {
        "funnel": {
            "source_files": len(manifest),
            "valid_sessions": len({r["source"] for r in p01_rows}),
            "valid_turns": len(p01_rows),
            "triggered_calls": len(plan_keys),
            "request_errors": recomputed_decisions["http_400"] + recomputed_decisions["disconnected"],
            "responses_received": len(live_responses),
            "model_skip": recomputed_decisions["skip"],
            "truncated": recomputed_decisions["truncated"],
            "invalid_output": recomputed_decisions["invalid"],
            "proposed_mutations": recomputed_proposed,
            "proposed_breakdown": {d: recomputed_decisions[d] for d in ("add", "merge", "supersede")},
            "rejected_proposals": recomputed_proposed_not_written,
            "actual_writes": recomputed_written,
            "written_breakdown": {w: recomputed_writes[w] for w in ("add", "merge", "supersede")},
            "tiers": dict(recomputed_tiers),
            "existing_context_calls": recomputed_existing_ctx,
            "total_known_tokens": recomputed_tokens,
            "tokens_per_write": round(recomputed_tokens / recomputed_written, 1),
            "tokens_per_active_write": round(recomputed_tokens / recomputed_tiers["active"], 1),
        },
        "validation_replay_exact_match": len(replay_mismatches) == 0,
        "validation_replay_mismatches": replay_mismatches,
        "rejected_48_summary": {
            "total": len(rejected_48_records),
            "by_stage": dict(rejected_stage_counts.most_common()),
            "by_primary_reason": dict(rejected_reason_counts.most_common()),
            "by_source_and_reason": {f"{k[0]}|{k[1]}": v for k, v in rejected_by_source.most_common()},
            "by_kind_and_reason": {f"{k[0]}|{k[1]}": v for k, v in rejected_by_kind.most_common()},
        },
        "truncation_50_analysis": {
            "truncated_group": summarize_group_metrics(trunc_metrics),
            "non_truncated_responses": summarize_group_metrics(nontrunc_resp_metrics),
            "partial_output_types": dict(trunc_partial_actions.most_common()),
            "trunc_rate_by_source": trunc_rate_table(resp_rows, lambda r: r["source_group"]),
            "trunc_rate_by_route": trunc_rate_table(resp_rows, lambda r: r["route"]),
            "trunc_rate_by_existing": trunc_rate_table(resp_rows, lambda r: f"existing_{r['existing_count']}"),
            "trunc_rate_by_tool_ev_count": trunc_rate_table(resp_rows, lambda r: f"tool_ev_{r['tool_ev_count']}"),
            "trunc_rate_by_input_chars_bucket": trunc_rate_table(
                resp_rows,
                lambda r: "0_lt4k" if r["input_chars"] < 4000 else "1_4k_8k" if r["input_chars"] < 8000 else "2_8k_14k" if r["input_chars"] < 14000 else "3_14k_plus",
            ),
            "trunc_rate_by_turn_errors": trunc_rate_table(resp_rows, lambda r: "has_error" if r["turn_errors"] > 0 else "no_error"),
            "trunc_rate_by_truncated_ev": trunc_rate_table(resp_rows, lambda r: "has_clipped_ev" if r["truncated_ev_count"] > 0 else "no_clipped_ev"),
            "all_50_items": trunc_metrics,
        },
        "infra_and_invalid": infra_and_invalid,
        "skip_135_analysis": skip_stats,
        "source_comparison": {
            "pi-web": source_summary("pi-web"),
            "agent-traces": source_summary("agent-traces"),
        },
    }
    save_json(OUT_DIR / "p2_extraction_funnel.json", p2_funnel)
    save_json(OUT_DIR / "p2_rejected_48_full.json", rejected_48_records)

    # =========================================================================
    # P3. EXTRACTED EXPERIENCE QUALITY INVENTORY (ALL 142 WRITES)
    # =========================================================================
    write_events: list[dict[str, Any]] = []
    unique_items_latest: dict[str, dict[str, Any]] = {}
    all_item_versions: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for key in plan_keys:
        res = live_records[key]
        applied = res["applied"]
        if applied not in ("add", "merge", "supersede"):
            continue
        prior = prior_store_by_key.get(key, [])
        prior_by_id = {it["itemId"]: it for it in prior}
        after = res["store"]
        changed_item = None
        prior_version_item = None
        if applied in ("add", "supersede"):
            for it in after:
                if it["itemId"] not in prior_by_id:
                    changed_item = it
                    break
        elif applied == "merge":
            for it in after:
                prev = prior_by_id.get(it["itemId"])
                if prev and prev["version"] != it["version"]:
                    changed_item = it
                    prior_version_item = prev
                    break
        assert changed_item is not None, f"Could not find written item for {key} ({applied})"

        inp = live_inputs[key]
        packet = json.loads(inp["messages"][1]["content"])
        ev_by_id = {e["id"]: e for e in packet["evidence"]}
        ref_rows = [ev_by_id.get(rid) for rid in (changed_item.get("evidenceIds") or [])]
        tool_refs = [r for r in ref_rows if r and "tool" in r]
        tm = turn_meta[key]
        leak = scan_item_leakage(changed_item)

        # Check whether tool refs in Claude Code had implicit is_error
        implicit_ref_count = 0
        if tm["harness"] == "claude_code":
            t_raw = turns_by_sid[tm["source"]][str(tm["node"])]
            call_implicit = {e["id"]: bool(e.get("implicit")) for e in t_raw["events"] if e["kind"] == "result"}
            for cid in (changed_item.get("evidenceCalls") or []):
                if call_implicit.get(cid):
                    implicit_ref_count += 1

        event_rec = {
            "write_index": len(write_events) + 1,
            "key": key,
            "source": tm["source"],
            "file": tm["file"],
            "source_group": tm["source_group"],
            "harness": tm["harness"],
            "cwd": tm["cwd"],
            "end_ts": tm["end_ts"],
            "applied": applied,
            "itemId": changed_item["itemId"],
            "version": changed_item["version"],
            "kind": changed_item["kind"],
            "origin": changed_item.get("origin"),
            "trustLevel": changed_item.get("trustLevel"),
            "triggerReason": changed_item.get("triggerReason"),
            "supersedes": changed_item.get("supersedes"),
            "title": changed_item["title"],
            "when": changed_item["when"],
            "unless": changed_item.get("unless", []),
            "content": changed_item["content"],
            "checks": changed_item.get("checks", []),
            "expectedEffect": changed_item.get("expectedEffect", ""),
            "evidenceIds": changed_item.get("evidenceIds", []),
            "tool_refs_count": len(tool_refs),
            "tool_refs_truncated_count": sum(1 for r in tool_refs if r.get("truncated")),
            "all_tool_refs_truncated": len(tool_refs) > 0 and all(r.get("truncated") for r in tool_refs),
            "implicit_status_refs_count": implicit_ref_count,
            "leakage_scan": leak,
            "prior_version_title": prior_version_item["title"] if prior_version_item else None,
            "raw_item": changed_item,
        }
        write_events.append(event_rec)
        all_item_versions[changed_item["itemId"]].append(event_rec)
        unique_items_latest[changed_item["itemId"]] = event_rec

    # Identify disabled (superseded) items across all final snapshots
    superseded_ids = set()
    for ev in write_events:
        if ev.get("supersedes"):
            superseded_ids.update(ev["supersedes"])

    # Compute redundancy / pairwise similarity across unique latest items using frozen tokenizer
    item_tokens: dict[str, set[str]] = {}
    for iid, rec in unique_items_latest.items():
        text = " ".join([rec["title"], rec["when"], " ".join(rec["content"])])
        item_tokens[iid] = set(bridge.call({"cmd": "tokenize", "text": text})["tokens"])

    iids = list(unique_items_latest.keys())
    near_dup_pairs = []
    same_session_pairs = []
    for i in range(len(iids)):
        for j in range(i + 1, len(iids)):
            a, b = iids[i], iids[j]
            sim = jaccard(item_tokens[a], item_tokens[b])
            if sim >= 0.35:
                pair = {
                    "sim": round(sim, 4),
                    "same_session": unique_items_latest[a]["source"] == unique_items_latest[b]["source"],
                    "same_cwd": unique_items_latest[a]["cwd"] == unique_items_latest[b]["cwd"],
                    "a": {"itemId": a, "key": unique_items_latest[a]["key"], "source_group": unique_items_latest[a]["source_group"], "title": unique_items_latest[a]["title"]},
                    "b": {"itemId": b, "key": unique_items_latest[b]["key"], "source_group": unique_items_latest[b]["source_group"], "title": unique_items_latest[b]["title"]},
                }
                near_dup_pairs.append(pair)
                if pair["same_session"]:
                    same_session_pairs.append(pair)
    near_dup_pairs.sort(key=lambda x: -x["sim"])

    # Language check on extracted items (CJK vs English)
    cjk_re = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
    items_with_cjk = sum(1 for r in unique_items_latest.values() if cjk_re.search(r["title"] + r["when"]))
    queries_with_cjk = sum(1 for tm in turn_meta.values() if cjk_re.search(tm["query_scrubbed"]))
    queries_with_cjk_by_sg = {
        sg: {
            "total": sum(1 for tm in turn_meta.values() if tm["source_group"] == sg),
            "cjk": sum(1 for tm in turn_meta.values() if tm["source_group"] == sg and cjk_re.search(tm["query_scrubbed"])),
            "english_only": sum(1 for tm in turn_meta.values() if tm["source_group"] == sg and not cjk_re.search(tm["query_scrubbed"])),
        }
        for sg in ("pi-web", "agent-traces")
    }
    items_cjk_by_sg = {
        sg: {
            "total": sum(1 for r in unique_items_latest.values() if r["source_group"] == sg),
            "cjk_title_or_when": sum(1 for r in unique_items_latest.values() if r["source_group"] == sg and cjk_re.search(r["title"] + r["when"])),
        }
        for sg in ("pi-web", "agent-traces")
    }

    p3_inventory = {
        "counts": {
            "total_write_events": len(write_events),
            "by_applied": dict(Counter(e["applied"] for e in write_events)),
            "unique_item_ids_created": len(unique_items_latest),
            "superseded_disabled_items": len(superseded_ids),
            "surviving_unique_items": len(unique_items_latest) - len(superseded_ids),
            "surviving_active_items": sum(
                1 for iid, r in unique_items_latest.items()
                if iid not in superseded_ids and r["trustLevel"] == "active"
            ),
            "surviving_observe_items": sum(
                1 for iid, r in unique_items_latest.items()
                if iid not in superseded_ids and r["trustLevel"] == "observe"
            ),
            "sessions_producing_any_write": len({e["source"] for e in write_events}),
            "writes_per_producing_session": quantiles(list(Counter(e["source"] for e in write_events).values())),
        },
        "composition_unique_latest": {
            "by_kind": dict(Counter(r["kind"] for r in unique_items_latest.values())),
            "by_origin": dict(Counter(r["origin"] for r in unique_items_latest.values())),
            "by_trustLevel": dict(Counter(r["trustLevel"] for r in unique_items_latest.values())),
            "by_source_group": dict(Counter(r["source_group"] for r in unique_items_latest.values())),
            "by_triggerReason": dict(Counter(r["triggerReason"] for r in unique_items_latest.values())),
        },
        "automated_risk_signals_142_writes": {
            "any_concrete_artifact_in_core": sum(e["leakage_scan"]["any_concrete_artifact"] for e in write_events),
            "has_file_or_path": sum(e["leakage_scan"]["has_file_or_path"] for e in write_events),
            "has_url": sum(e["leakage_scan"]["has_url"] for e in write_events),
            "has_hash_or_uuid": sum(e["leakage_scan"]["has_hash_or_uuid"] for e in write_events),
            "has_line_number": sum(e["leakage_scan"]["has_line_number"] for e in write_events),
            "has_ip_or_port": sum(e["leakage_scan"]["has_ip_or_port"] for e in write_events),
            "all_tool_refs_truncated": sum(e["all_tool_refs_truncated"] for e in write_events),
            "any_tool_ref_truncated": sum(e["tool_refs_truncated_count"] > 0 for e in write_events),
            "claude_implicit_status_refs_writes": sum(e["implicit_status_refs_count"] > 0 for e in write_events),
            "empty_unless": sum(e["leakage_scan"]["unless_count"] == 0 for e in write_events),
            "total_chars": quantiles([e["leakage_scan"]["total_chars"] for e in write_events]),
            "step_count": quantiles([e["leakage_scan"]["step_count"] for e in write_events]),
            "check_count": quantiles([e["leakage_scan"]["check_count"] for e in write_events]),
        },
        "language_mismatch_signal": {
            "queries_with_cjk_total": queries_with_cjk,
            "queries_by_source_group": queries_with_cjk_by_sg,
            "items_with_cjk_total": items_with_cjk,
            "items_by_source_group": items_cjk_by_sg,
        },
        "redundancy_scan": {
            "pairs_jaccard_ge_035": len(near_dup_pairs),
            "pairs_jaccard_ge_050": sum(p["sim"] >= 0.50 for p in near_dup_pairs),
            "same_session_pairs_ge_035": len(same_session_pairs),
            "top_30_similar_pairs": near_dup_pairs[:30],
        },
        "merge_and_supersede_events": [
            {k: v for k, v in e.items() if k != "raw_item"}
            for e in write_events if e["applied"] in ("merge", "supersede")
        ],
    }
    save_json(OUT_DIR / "p3_quality_inventory.json", p3_inventory)
    save_json(
        OUT_DIR / "p3_all_142_writes.json",
        [{k: v for k, v in e.items() if k != "raw_item"} for e in write_events],
    )

    # =========================================================================
    # P4. TEMPORAL RETRIEVAL & REUSE REPLAY (3 ISOLATED TRACKS)
    # =========================================================================
    # Helper to clone items into a target workspaceId with consistent timestamps
    def clone_item_for_pool(raw_item: dict[str, Any], target_ws: str, source_end_ts: int | None, no_decay_ts: int) -> dict[str, Any]:
        it = json.loads(json.dumps(raw_item))
        it["workspaceId"] = target_ws
        ts_iso = fmt_iso(source_end_ts) if source_end_ts else fmt_iso(no_decay_ts)
        it["createdAt"] = ts_iso
        it["updatedAt"] = ts_iso
        return it

    # --- TRACK A: STRICT NATIVE BASELINE ISOLATION (SAME SESSION, STRICT BRANCH ANCESTORS) ---
    # Walk every path of every session; at turn i, pool = exact live store snapshot from turns < i.
    # Evaluate each unique (source, node) once (since shared prefixes share identical snapshots!).
    track_a_pre_results = []
    track_a_err_results = []
    seen_a_turns: set[str] = set()
    fixed_now_ms = parse_iso_ms("2026-12-30T12:00:00Z")

    for entry in manifest:
        sid = entry["source"]
        if entry["harness"] == "cursor":
            continue
        turns = turns_by_sid[sid]
        for path in paths_by_sid[sid]:
            cur_store: list[dict[str, Any]] = []
            for pos, node_k in enumerate(path):
                key = f"{sid}-{node_k}"
                t = turns.get(node_k)
                if not t or not t.get("query"):
                    continue
                if key not in seen_a_turns:
                    seen_a_turns.add(key)
                    tm = turn_meta[key]
                    active_in_pool = [
                        it for it in cur_store
                        if it.get("trustLevel") == "active" and it.get("state") not in ("suspended", "retired")
                    ]
                    if active_in_pool:
                        pre = bridge.call({
                            "cmd": "replay_recall",
                            "items": cur_store,
                            "query": tm["query_scrubbed"],
                            "workspaceId": sid,
                            "timing": "pre_task",
                            "nowMs": fixed_now_ms,
                            "limit": 4,
                        })
                        track_a_pre_results.append({
                            "key": key,
                            "source": sid,
                            "source_group": tm["source_group"],
                            "harness": tm["harness"],
                            "pool_size": len(cur_store),
                            "active_pool_size": len(active_in_pool),
                            "query_preview": tm["query_scrubbed"][:200],
                            **pre,
                        })
                        # On-error recall for turns with real tool errors
                        excl = [pre["lexicalSelected"]["itemId"]] if pre["lexicalSelected"] else []
                        for err_idx, err in enumerate(tm["non_empty_errors"]):
                            err_q = "\n".join(x for x in (err["tool"], err["error"], tm["query_scrubbed"][:300]) if x)
                            er = bridge.call({
                                "cmd": "replay_recall",
                                "items": cur_store,
                                "query": err_q,
                                "workspaceId": sid,
                                "timing": "on_error",
                                "excludeIds": excl,
                                "nowMs": fixed_now_ms,
                                "limit": 4,
                            })
                            track_a_err_results.append({
                                "key": key,
                                "err_idx": err_idx,
                                "source": sid,
                                "source_group": tm["source_group"],
                                "tool": err["tool"],
                                "error_preview": err["error"][:160],
                                "active_pool_size": len(active_in_pool),
                                **er,
                            })
                # Advance store AFTER evaluating turn i (strictly no future leakage!)
                if key in live_records:
                    cur_store = live_records[key]["store"]

    def summarize_recall_track(pre_rows: list[dict[str, Any]], err_rows: list[dict[str, Any]]) -> dict[str, Any]:
        pre_bm25_hit = [r for r in pre_rows if r["bm25Total"] > 0]
        pre_lex_hit = [r for r in pre_rows if r["lexicalSelected"] is not None]
        err_bm25_hit = [r for r in err_rows if r["bm25Total"] > 0]
        err_lex_hit = [r for r in err_rows if r["lexicalSelected"] is not None]
        # Distinct turns with errors
        err_turn_keys = sorted({r["key"] for r in err_rows})
        err_turn_bm25 = sorted({r["key"] for r in err_bm25_hit})
        err_turn_lex = sorted({r["key"] for r in err_lex_hit})
        # Which unique items were ever retrieved in top-4 or lexical?
        items_in_top4 = set()
        items_in_lex = set()
        for r in pre_rows + err_rows:
            for c in r["candidates"]:
                items_in_top4.add(c["itemId"])
            if r["lexicalSelected"]:
                items_in_lex.add(r["lexicalSelected"]["itemId"])
        return {
            "pre_task": {
                "eligible_turns_with_nonempty_active_pool": len(pre_rows),
                "bm25_any_candidate_turns": len(pre_bm25_hit),
                "bm25_candidate_rate": round(len(pre_bm25_hit) / len(pre_rows), 4) if pre_rows else 0.0,
                "lexical_selected_turns": len(pre_lex_hit),
                "lexical_select_rate": round(len(pre_lex_hit) / len(pre_rows), 4) if pre_rows else 0.0,
                "lexical_too_long_blocked": sum(1 for r in pre_rows if r.get("lexicalTooLong")),
                "top1_score_when_hit": quantiles([r["candidates"][0]["score"] for r in pre_bm25_hit]),
                "bm25_total_candidates_when_hit": quantiles([r["bm25Total"] for r in pre_bm25_hit]),
                "by_source_group": {
                    sg: {
                        "eligible": sum(1 for r in pre_rows if r["source_group"] == sg),
                        "bm25_hit": sum(1 for r in pre_bm25_hit if r["source_group"] == sg),
                        "lexical_hit": sum(1 for r in pre_lex_hit if r["source_group"] == sg),
                    }
                    for sg in ("pi-web", "agent-traces")
                },
            },
            "on_error": {
                "eligible_error_events": len(err_rows),
                "eligible_error_turns": len(err_turn_keys),
                "bm25_any_candidate_events": len(err_bm25_hit),
                "bm25_any_candidate_turns": len(err_turn_bm25),
                "bm25_event_rate": round(len(err_bm25_hit) / len(err_rows), 4) if err_rows else 0.0,
                "lexical_selected_events": len(err_lex_hit),
                "lexical_selected_turns": len(err_turn_lex),
                "lexical_event_rate": round(len(err_lex_hit) / len(err_rows), 4) if err_rows else 0.0,
            },
            "distinct_items_ever_in_top4": len(items_in_top4),
            "distinct_items_ever_lexical_selected": len(items_in_lex),
        }

    # --- TRACK B (EXPLORATORY): SAME REAL CWD WORKSPACE, STRICT CHRONOLOGICAL CROSS-SESSION ---
    # --- TRACK C (EXPLORATORY): GLOBAL SHARED POOL, STRICT CHRONOLOGICAL CROSS-SESSION ---
    # Build chronological list of final-version non-disabled active items with their exact source turn end_ts.
    # For merge items, use the timestamp of each version write? Better: at test time t, include latest version
    # of each item written at ts < t (excluding items superseded before t)!
    def build_chronological_pool_at(
        test_tm: dict[str, Any],
        target_ws: str,
        same_cwd_only: bool,
        enforce_decay: bool,
    ) -> tuple[list[dict[str, Any]], dict[str, int]]:
        t_start = test_tm["start_ts"]
        if t_start is None:
            return [], {"skipped_no_ts": 1}
        test_sid = test_tm["source"]
        test_qhash = test_tm["query_hash"]
        test_qtoks = query_tokens_by_key[test_tm["key"]]

        # Track latest version per itemId written strictly BEFORE test turn start_ts, from OTHER sessions
        latest_by_id: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        disabled_before: set[str] = set()
        excluded_stats = Counter()

        for ev in write_events:
            ev_ts = ev["end_ts"]
            if ev_ts is None or ev_ts >= t_start:
                excluded_stats["future_or_same_ts"] += 1
                continue
            if ev["source"] == test_sid:
                excluded_stats["same_session"] += 1
                continue
            if same_cwd_only and ev["cwd"] != test_tm["cwd"]:
                excluded_stats["different_cwd"] += 1
                continue
            # Anti-leakage: exclude experiences extracted from identical or near-duplicate query
            src_tm = turn_meta[ev["key"]]
            if src_tm["query_hash"] == test_qhash or src_tm["turn_hash"] == test_tm["turn_hash"]:
                excluded_stats["exact_dup_query_or_turn"] += 1
                continue
            if jaccard(query_tokens_by_key[ev["key"]], test_qtoks) >= 0.85:
                excluded_stats["near_dup_query_ge_085"] += 1
                continue
            if ev.get("supersedes"):
                disabled_before.update(ev["supersedes"])
            prev_pair = latest_by_id.get(ev["itemId"])
            if prev_pair is None or ev["version"] >= prev_pair[0]["version"]:
                latest_by_id[ev["itemId"]] = (ev, ev["raw_item"])

        pool = []
        for iid, (ev, raw_it) in latest_by_id.items():
            if iid in disabled_before:
                continue
            # Use source turn timestamp when enforce_decay=True; else pin to t_start so decay doesn't fire
            ts_for_item = ev["end_ts"] if enforce_decay else t_start
            pool.append(clone_item_for_pool(raw_it, target_ws, ts_for_item, t_start))
        return pool, dict(excluded_stats)

    def run_exploratory_track(same_cwd_only: bool, enforce_decay: bool) -> dict[str, Any]:
        pre_res = []
        err_res = []
        excl_totals = Counter()
        sorted_turns = sorted(
            turn_meta.values(),
            key=lambda x: (x["start_ts"] or 0, x["source"], x["node"]),
        )
        for tm in sorted_turns:
            if same_cwd_only and not tm["cwd"]:
                continue
            ws_id = tm["cwd"] if same_cwd_only else "__global_exploratory__"
            pool, excl_stat = build_chronological_pool_at(tm, ws_id, same_cwd_only, enforce_decay)
            for k, v in excl_stat.items():
                excl_totals[k] += v
            active_pool = [it for it in pool if it.get("trustLevel") == "active"]
            if not active_pool:
                continue
            now_ms = tm["start_ts"]
            pre = bridge.call({
                "cmd": "replay_recall",
                "items": pool,
                "query": tm["query_scrubbed"],
                "workspaceId": ws_id,
                "timing": "pre_task",
                "nowMs": now_ms,
                "limit": 4,
            })
            # Attach source metadata to candidates for cross-source pollution analysis
            for c in pre["candidates"]:
                src_rec = unique_items_latest.get(c["itemId"])
                if src_rec:
                    c["item_source_group"] = src_rec["source_group"]
                    c["item_cwd"] = src_rec["cwd"]
                    c["item_key"] = src_rec["key"]
            pre_res.append({
                "key": tm["key"],
                "source": tm["source"],
                "source_group": tm["source_group"],
                "harness": tm["harness"],
                "cwd": tm["cwd"],
                "start_ts": fmt_iso(tm["start_ts"]),
                "active_pool_size": len(active_pool),
                "query_preview": tm["query_scrubbed"][:200],
                **pre,
            })
            excl_ids = [pre["lexicalSelected"]["itemId"]] if pre["lexicalSelected"] else []
            for err_idx, err in enumerate(tm["non_empty_errors"]):
                err_q = "\n".join(x for x in (err["tool"], err["error"], tm["query_scrubbed"][:300]) if x)
                er = bridge.call({
                    "cmd": "replay_recall",
                    "items": pool,
                    "query": err_q,
                    "workspaceId": ws_id,
                    "timing": "on_error",
                    "excludeIds": excl_ids,
                    "nowMs": now_ms,
                    "limit": 4,
                })
                for c in er["candidates"]:
                    src_rec = unique_items_latest.get(c["itemId"])
                    if src_rec:
                        c["item_source_group"] = src_rec["source_group"]
                        c["item_cwd"] = src_rec["cwd"]
                        c["item_key"] = src_rec["key"]
                err_res.append({
                    "key": tm["key"],
                    "err_idx": err_idx,
                    "source": tm["source"],
                    "source_group": tm["source_group"],
                    "cwd": tm["cwd"],
                    "tool": err["tool"],
                    "error_preview": err["error"][:160],
                    "active_pool_size": len(active_pool),
                    **er,
                })
        summary = summarize_recall_track(pre_res, err_res)
        # Check cross-source & cross-cwd matches in exploratory track
        cross_source_top1 = sum(
            1 for r in pre_res if r["candidates"] and r["candidates"][0].get("item_source_group") != r["source_group"]
        )
        cross_source_lex = sum(
            1 for r in pre_res
            if r["lexicalSelected"]
            and unique_items_latest[r["lexicalSelected"]["itemId"]]["source_group"] != r["source_group"]
        )
        same_cwd_lex = sum(
            1 for r in pre_res
            if r["lexicalSelected"]
            and unique_items_latest[r["lexicalSelected"]["itemId"]]["cwd"] == r["cwd"]
            and r["cwd"] is not None
        )
        summary["cross_boundary_diagnostics"] = {
            "pre_top1_from_other_source_group": cross_source_top1,
            "pre_lexical_from_other_source_group": cross_source_lex,
            "pre_lexical_from_same_cwd": same_cwd_lex,
            "exclusion_counts": dict(excl_totals),
        }
        return {"summary": summary, "pre_results": pre_res, "err_results": err_res}

    track_a_summary = summarize_recall_track(track_a_pre_results, track_a_err_results)
    track_b_nodecay = run_exploratory_track(same_cwd_only=True, enforce_decay=False)
    track_b_decay = run_exploratory_track(same_cwd_only=True, enforce_decay=True)
    track_c_nodecay = run_exploratory_track(same_cwd_only=False, enforce_decay=False)
    track_c_decay = run_exploratory_track(same_cwd_only=False, enforce_decay=True)

    # Language-barrier diagnostic for retrieval: compare BM25 hit rates on CJK vs English-only queries
    def lang_hit_stats(pre_rows: list[dict[str, Any]]) -> dict[str, Any]:
        out = {}
        for label, pred in [("cjk_query", lambda r: bool(cjk_re.search(turn_meta[r["key"]]["query_scrubbed"]))),
                            ("english_only_query", lambda r: not cjk_re.search(turn_meta[r["key"]]["query_scrubbed"]))]:
            sub = [r for r in pre_rows if pred(r)]
            bm = sum(1 for r in sub if r["bm25Total"] > 0)
            lx = sum(1 for r in sub if r["lexicalSelected"] is not None)
            out[label] = {
                "eligible": len(sub),
                "bm25_hit": bm,
                "bm25_rate": round(bm / len(sub), 4) if sub else 0.0,
                "lexical_hit": lx,
                "lexical_rate": round(lx / len(sub), 4) if sub else 0.0,
            }
        return out

    p4_report = {
        "track_a_native_same_session_branch": {
            "description": "Strict native baseline isolation (same source session, strictly earlier turns on same parent-chain branch, no future leakage).",
            "summary": track_a_summary,
            "lang_split": lang_hit_stats(track_a_pre_results),
            "pre_hits_sample": [r for r in track_a_pre_results if r["lexicalSelected"] is not None],
            "err_hits_sample": [r for r in track_a_err_results if r["lexicalSelected"] is not None],
            "pre_bm25_all": [r for r in track_a_pre_results if r["bm25Total"] > 0],
        },
        "track_b_same_cwd_chronological_exploratory": {
            "description": "Exploratory workspace-scoped replay grouping sessions by anonymized real cwd, strictly chronological cross-session, excluding exact/near-duplicate queries.",
            "summary_no_decay": track_b_nodecay["summary"],
            "summary_with_60d_decay": track_b_decay["summary"],
            "lang_split_no_decay": lang_hit_stats(track_b_nodecay["pre_results"]),
            "pre_lexical_hits_no_decay": [r for r in track_b_nodecay["pre_results"] if r["lexicalSelected"] is not None],
            "err_lexical_hits_no_decay": [r for r in track_b_nodecay["err_results"] if r["lexicalSelected"] is not None],
        },
        "track_c_global_pool_chronological_exploratory": {
            "description": "Exploratory cross-session global pool, strictly chronological cross-session, excluding exact/near-duplicate queries. NOT comparable to native workspace-isolated baseline.",
            "summary_no_decay": track_c_nodecay["summary"],
            "summary_with_60d_decay": track_c_decay["summary"],
            "lang_split_no_decay": lang_hit_stats(track_c_nodecay["pre_results"]),
            "pre_lexical_hits_count": sum(1 for r in track_c_nodecay["pre_results"] if r["lexicalSelected"] is not None),
            "err_lexical_hits_count": sum(1 for r in track_c_nodecay["err_results"] if r["lexicalSelected"] is not None),
        },
    }
    save_json(OUT_DIR / "p4_retrieval_replay.json", p4_report)
    save_json(OUT_DIR / "p4_track_b_all_pre.json", track_b_nodecay["pre_results"])
    save_json(OUT_DIR / "p4_track_c_all_pre.json", track_c_nodecay["pre_results"])
    save_json(OUT_DIR / "p4_track_a_all_pre.json", track_a_pre_results)

    # =========================================================================
    # GENERATE REPRODUCIBLE STRATIFIED AUDIT SAMPLE PACKS (SEED=20261230)
    # =========================================================================
    rng = random.Random(SEED)
    audit_dir = OUT_DIR / "audit_samples"
    audit_dir.mkdir(parents=True, exist_ok=True)

    # --- Sample Pack 1: P1 Blind Trigger Audit (N=72 stratified across triggered & non-triggered strata) ---
    # Stratified across 8 exhaustive strata covering all 585 turns so we can compute exact stratified
    # Horvitz-Thompson population estimates of Trigger Precision, Recall, F1!
    p1_strata_defs = [
        ("trig_tools_pi", lambda tm: tm["route"] == "tools" and tm["source_group"] == "pi-web", 14),
        ("trig_tools_at", lambda tm: tm["route"] == "tools" and tm["source_group"] == "agent-traces", 12),
        ("trig_followup", lambda tm: tm["route"] == "followup", 8),
        ("trig_text", lambda tm: tm["route"] == "text", 6),
        ("nontrig_budget_pi", lambda tm: tm["route"] == "budget" and tm["source_group"] == "pi-web", 8),
        ("nontrig_budget_at", lambda tm: tm["route"] == "budget" and tm["source_group"] == "agent-traces", 8),
        ("nontrig_boundary", lambda tm: tm["route"] == "boundary", 8),
        ("nontrig_overflow", lambda tm: tm["route"] == "trace_overflow", 6),
        ("nontrig_other_small", lambda tm: tm["route"] in ("short_text", "single_lookup", "empty", "text_budget"), 6),
    ]
    p1_sample_pack = {"seed": SEED, "strata": {}, "items": []}
    assigned = set()
    for sname, pred, k_take in p1_strata_defs:
        members = sorted([tm for tm in turn_meta.values() if pred(tm)], key=lambda x: x["key"])
        for m in members:
            assert m["key"] not in assigned, f"Overlapping stratum for {m['key']}"
            assigned.add(m["key"])
        chosen = rng.sample(members, min(k_take, len(members)))
        p1_sample_pack["strata"][sname] = {"population": len(members), "sampled": len(chosen)}
        for tm in chosen:
            t_raw = turns_by_sid[tm["source"]][str(tm["node"])]
            # Build concise, scrubbed turn digest (BLIND to model skip/add decision!)
            tool_digest = []
            calls_map = {}
            for ev in t_raw["events"]:
                if ev["kind"] == "call":
                    calls_map[ev["id"]] = ev
                elif ev["kind"] == "result":
                    c = calls_map.get(ev["id"])
                    if c:
                        args_s = c["args"] if isinstance(c["args"], str) else json.dumps(c["args"], ensure_ascii=False)
                        tool_digest.append({
                            "step": ev["step"],
                            "tool": c["tool"],
                            "ok": not ev["error"],
                            "implicit": bool(ev.get("implicit")),
                            "args": scrub_text(args_s)[:220],
                            "out": scrub_text(ev.get("text") or "")[:320],
                        })
            ans_list = [scrub_text(ev.get("text") or "") for ev in t_raw["events"] if ev["kind"] == "answer" and ev.get("text")]
            final_ans = ans_list[-1] if ans_list else ""
            p1_sample_pack["items"].append({
                "key": tm["key"],
                "stratum": sname,
                "source_group": tm["source_group"],
                "harness": tm["harness"],
                "triggered": tm["triggered"],
                "route": tm["route"],
                "path_pos": tm["path_pos"],
                "num_tool_calls": tm["num_tool_calls"],
                "n_errors": tm["n_errors"],
                "has_changed_arg_recovery": tm["has_changed_arg_recovery"],
                "prev_query": tm["prev_query_preview"],
                "query": tm["query_scrubbed"][:700],
                "tool_digest_head_err_tail": (
                    tool_digest[:4]
                    + [td for td in tool_digest[4:-2] if not td["ok"]][:4]
                    + tool_digest[-2:]
                ) if len(tool_digest) > 6 else tool_digest,
                "final_answer": final_ans[:800],
            })
    assert len(assigned) == 585, f"Strata must partition 585 turns, got {len(assigned)}"
    save_json(audit_dir / "p1_sample_pack.json", p1_sample_pack)

    # --- Sample Pack 2: P2 Model Skip Audit (N=30 stratified from 135 skips) ---
    p2_skip_strata = [
        ("skip_with_error", lambda r: r["n_errors"] > 0, 12),
        ("skip_tools_no_error", lambda r: r["route"] == "tools" and r["n_errors"] == 0, 10),
        ("skip_followup_or_text", lambda r: r["route"] in ("followup", "text"), 8),
    ]
    p2_skip_pack = {"seed": SEED, "strata": {}, "items": []}
    for sname, pred, k_take in p2_skip_strata:
        members = sorted([r for r in skip_rows if pred(r)], key=lambda x: x["key"])
        chosen = rng.sample(members, min(k_take, len(members)))
        p2_skip_pack["strata"][sname] = {"population": len(members), "sampled": len(chosen)}
        for r in chosen:
            inp = live_inputs[r["key"]]
            packet = json.loads(inp["messages"][1]["content"])
            p2_skip_pack["items"].append({
                "key": r["key"],
                "stratum": sname,
                "source_group": r["source_group"],
                "route": r["route"],
                "n_errors": r["n_errors"],
                "num_tool_calls": r["num_tool_calls"],
                "has_changed_arg_recovery": r["has_changed_arg_recovery"],
                "model_skip_reason": r["model_skip_reason"],
                "existing_titles": [e["title"] for e in packet.get("existing", [])],
                "task": packet["task"][:600],
                "evidence_digest": [
                    {
                        "id": e["id"],
                        "tool": e.get("tool"),
                        "ok": e.get("ok"),
                        "truncated": e.get("truncated"),
                        "args": (e.get("args") or "")[:200],
                        "text_or_out": (e.get("output") or e.get("text") or "")[:400],
                    }
                    for e in packet["evidence"]
                ],
            })
    save_json(audit_dir / "p2_skip_sample_pack.json", p2_skip_pack)

    # --- Sample Pack 3: P3 Deep 10-Dimension Quality Audit (N=48 stratified across all 142 writes) ---
    # Include ALL 5 merge/supersede events + stratified sample of add writes across (source_group x trustLevel x origin)
    p3_strata_defs = [
        ("merge_supersede_all", lambda e: e["applied"] in ("merge", "supersede"), 5),
        ("add_pi_active_method", lambda e: e["applied"] == "add" and e["source_group"] == "pi-web" and e["trustLevel"] == "active" and e["origin"] == "tool_method", 12),
        ("add_pi_active_pitfall_fb", lambda e: e["applied"] == "add" and e["source_group"] == "pi-web" and e["trustLevel"] == "active" and e["origin"] != "tool_method", 7),
        ("add_pi_observe", lambda e: e["applied"] == "add" and e["source_group"] == "pi-web" and e["trustLevel"] == "observe", 6),
        ("add_at_active_method", lambda e: e["applied"] == "add" and e["source_group"] == "agent-traces" and e["trustLevel"] == "active" and e["origin"] == "tool_method", 10),
        ("add_at_active_pitfall_fb", lambda e: e["applied"] == "add" and e["source_group"] == "agent-traces" and e["trustLevel"] == "active" and e["origin"] != "tool_method", 5),
        ("add_at_observe", lambda e: e["applied"] == "add" and e["source_group"] == "agent-traces" and e["trustLevel"] == "observe", 5),
    ]
    p3_pack = {"seed": SEED, "strata": {}, "items": []}
    p3_assigned = set()
    for sname, pred, k_take in p3_strata_defs:
        members = sorted([e for e in write_events if pred(e)], key=lambda x: x["key"])
        for m in members:
            assert m["key"] not in p3_assigned
            p3_assigned.add(m["key"])
        chosen = rng.sample(members, min(k_take, len(members)))
        p3_pack["strata"][sname] = {"population": len(members), "sampled": len(chosen)}
        for e in chosen:
            inp = live_inputs[e["key"]]
            packet = json.loads(inp["messages"][1]["content"])
            p3_pack["items"].append({
                "key": e["key"],
                "stratum": sname,
                "source_group": e["source_group"],
                "harness": e["harness"],
                "applied": e["applied"],
                "itemId": e["itemId"],
                "version": e["version"],
                "kind": e["kind"],
                "origin": e["origin"],
                "trustLevel": e["trustLevel"],
                "title": e["title"],
                "when": e["when"],
                "unless": e["unless"],
                "content": e["content"],
                "checks": e["checks"],
                "expectedEffect": e["expectedEffect"],
                "evidenceIds": e["evidenceIds"],
                "all_tool_refs_truncated": e["all_tool_refs_truncated"],
                "implicit_status_refs_count": e["implicit_status_refs_count"],
                "leakage_scan": e["leakage_scan"],
                "task": packet["task"][:500],
                "referenced_evidence": [
                    {
                        "id": ev["id"],
                        "tool": ev.get("tool"),
                        "ok": ev.get("ok"),
                        "truncated": ev.get("truncated"),
                        "args": (ev.get("args") or "")[:300],
                        "text_or_out": (ev.get("output") or ev.get("text") or "")[:600],
                    }
                    for ev in packet["evidence"] if ev["id"] in set(e["evidenceIds"])
                ],
                "other_evidence_ids": [ev["id"] for ev in packet["evidence"] if ev["id"] not in set(e["evidenceIds"])],
            })
    assert len(p3_assigned) == len(write_events), f"P3 strata cover {len(p3_assigned)}/{len(write_events)}"
    save_json(audit_dir / "p3_sample_pack.json", p3_pack)

    # --- Sample Pack 4: P4 Retrieval Relevance & Reuse Opportunity Audit ---
    # 1) All Track A lexical hits + sample of Track A BM25 top-4 candidates
    # 2) All Track B (same-CWD chronological) lexical hits + stratified sample of Track B BM25 top-4 candidates
    # 3) Sample of Track C (global exploratory) lexical hits (to inspect cross-domain false-positive pollution)
    # 4) Reverse reuse opportunity pack: stratified 30 surviving active items paired with their top-5
    #    temporally later turns in same-CWD (or global) by lexical overlap + random later turns, to check missed recalls!
    def enrich_candidates(row: dict[str, Any]) -> dict[str, Any]:
        cands = []
        for c in row["candidates"]:
            rec = unique_items_latest.get(c["itemId"])
            cands.append({
                **c,
                "when": rec["when"] if rec else None,
                "steps": rec["content"][:3] if rec else None,
                "unless": rec["unless"][:2] if rec else None,
                "item_cwd": rec["cwd"] if rec else None,
                "item_source_group": rec["source_group"] if rec else None,
            })
        return {
            "key": row["key"],
            "source_group": row["source_group"],
            "cwd": turn_meta[row["key"]]["cwd"],
            "query": turn_meta[row["key"]]["query_scrubbed"][:400],
            "bm25Total": row["bm25Total"],
            "lexicalSelectedId": row["lexicalSelected"]["itemId"] if row["lexicalSelected"] else None,
            "candidates": cands,
        }

    p4_audit_pack = {
        "seed": SEED,
        "track_a_pre_all_bm25_hits": [enrich_candidates(r) for r in track_a_pre_results if r["bm25Total"] > 0],
        "track_a_err_all_bm25_hits": [
            {
                "key": r["key"],
                "source_group": r["source_group"],
                "tool": r["tool"],
                "error_preview": r["error_preview"],
                "query": turn_meta[r["key"]]["query_scrubbed"][:250],
                "lexicalSelectedId": r["lexicalSelected"]["itemId"] if r["lexicalSelected"] else None,
                "candidates": [
                    {**c, "when": unique_items_latest[c["itemId"]]["when"], "steps": unique_items_latest[c["itemId"]]["content"][:2]}
                    for c in r["candidates"] if c["itemId"] in unique_items_latest
                ],
            }
            for r in track_a_err_results if r["bm25Total"] > 0
        ],
        "track_b_pre_lexical_hits": [
            enrich_candidates(r) for r in track_b_nodecay["pre_results"] if r["lexicalSelected"] is not None
        ],
        "track_b_pre_bm25_nonlex_sample": [
            enrich_candidates(r)
            for r in rng.sample(
                [r for r in track_b_nodecay["pre_results"] if r["bm25Total"] > 0 and r["lexicalSelected"] is None],
                min(20, sum(1 for r in track_b_nodecay["pre_results"] if r["bm25Total"] > 0 and r["lexicalSelected"] is None)),
            )
        ],
        "track_c_pre_lexical_sample": [
            enrich_candidates(r)
            for r in rng.sample(
                [r for r in track_c_nodecay["pre_results"] if r["lexicalSelected"] is not None],
                min(25, sum(1 for r in track_c_nodecay["pre_results"] if r["lexicalSelected"] is not None)),
            )
        ],
    }
    save_json(audit_dir / "p4_retrieval_sample_pack.json", p4_audit_pack)

    print("DIAGNOSIS_SCRIPTS_COMPLETED", OUT_DIR)
    print("Integrity hashes ok:", integrity["frozen_hashes_all_match"], "sources:", source_hash_ok, "/", len(manifest))
    print("Replay exact match:", p2_funnel["validation_replay_exact_match"], "mismatches:", len(replay_mismatches))
    print("Rejected 48 reasons:", dict(rejected_reason_counts.most_common()))
    print("Track A pre:", track_a_summary["pre_task"])
    print("Track B (same-CWD) pre no-decay:", track_b_nodecay["summary"]["pre_task"])
    print("Track C (global) pre no-decay:", track_c_nodecay["summary"]["pre_task"])


if __name__ == "__main__":
    main()
