"""Minimal 4-request probe against the configured OpenAI-compatible gateway
to distinguish model output, gateway/server streaming parser, and DSH adapter
responsibility for bash tool-call argument truncation around `<<` heredocs.

Never prints or persists API keys.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import time
import urllib.error
import urllib.request

from experiments.autonomous import runtime

BASH_TOOL = {
    "type": "function",
    "function": {
        "name": "bash",
        "description": "Execute a bash command.",
        "parameters": {
            "type": "object",
            "properties": {
                "description": {"type": "string"},
                "command": {"type": "string"},
            },
            "required": ["description", "command"],
        },
    },
}

CASES = [
    (
        "c1_py_heredoc_stream",
        True,
        "请使用 bash 工具通过 python3 标准输入 heredoc（python3 - <<'EOF'）打印数字 42。",
    ),
    (
        "c2_py_heredoc_nonstream",
        False,
        "请使用 bash 工具通过 python3 标准输入 heredoc（python3 - <<'EOF'）打印数字 42。",
    ),
    (
        "c3_cat_heredoc_stream",
        True,
        "请使用 bash 工具通过 cat heredoc（cat <<'EOF'）输出 hello。",
    ),
    (
        "c4_py_inline_stream",
        True,
        "请使用 bash 工具通过单行 python3 -c 打印数字 42。",
    ),
]


def _analyze_tool_args(raw_args: str):
    try:
        parsed = json.loads(raw_args)
        return dict(json_valid=True, json_error=None, contains_heredoc="<<" in raw_args, parsed_command=parsed.get("command") if isinstance(parsed, dict) else None)
    except Exception as exc:
        return dict(json_valid=False, json_error=str(exc), contains_heredoc="<<" in raw_args, parsed_command=None)


def run_case(base_url: str, api_key: str, model: str, name: str, stream: bool, prompt: str, out_dir: Path):
    url = base_url.rstrip("/") + "/chat/completions"
    body = {
        "model": model,
        "stream": stream,
        "max_tokens": 512,
        "temperature": 0,
        "tools": [BASH_TOOL],
        "messages": [
            {"role": "system", "content": "You are a helpful coding assistant."},
            {"role": "user", "content": prompt},
        ],
    }
    if stream:
        body["stream_options"] = {"include_usage": True}

    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )

    started = time.monotonic()
    raw_lines: list[str] = []
    status = None
    error_body = None
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            status = resp.status
            if stream:
                for raw in resp:
                    raw_lines.append(raw.decode("utf-8", errors="replace").rstrip("\r\n"))
            else:
                raw_lines.append(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        status = exc.code
        error_body = exc.read().decode("utf-8", errors="replace")
        raw_lines.append(error_body)
    except Exception as exc:
        error_body = f"{type(exc).__name__}: {exc}"
        raw_lines.append(error_body)

    elapsed_ms = round((time.monotonic() - started) * 1000)
    (out_dir / f"{name}.raw.txt").write_text("\n".join(raw_lines) + "\n", encoding="utf-8")

    summary: dict = {
        "case": name,
        "stream": stream,
        "http_status": status,
        "elapsed_ms": elapsed_ms,
        "error": error_body[:400] if error_body else None,
        "usage": None,
        "finish_reasons": [],
        "tool_calls": [],
    }
    if error_body is not None:
        return summary

    if not stream:
        data = json.loads(raw_lines[0])
        summary["usage"] = data.get("usage")
        for choice in data.get("choices", []):
            if choice.get("finish_reason"):
                summary["finish_reasons"].append(choice["finish_reason"])
            msg = choice.get("message", {})
            for idx, tc in enumerate(msg.get("tool_calls") or []):
                fn = tc.get("function") or {}
                args = fn.get("arguments", "")
                summary["tool_calls"].append({
                    "index": idx,
                    "name": fn.get("name"),
                    "joined_arguments": args,
                    **_analyze_tool_args(args),
                })
        return summary

    # Parse SSE stream
    per_tc: dict[int, dict] = {}
    sample_empty_sse: list[dict] = []
    for line in raw_lines:
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            chunk = json.loads(payload)
        except Exception:
            continue
        if chunk.get("usage"):
            summary["usage"] = chunk["usage"]
        for choice in chunk.get("choices") or []:
            fr = choice.get("finish_reason")
            if fr:
                summary["finish_reasons"].append(fr)
            delta = choice.get("delta") or {}
            for tc in delta.get("tool_calls") or []:
                idx = tc.get("index", 0)
                st = per_tc.setdefault(idx, {
                    "index": idx,
                    "name": None,
                    "chunks": [],
                })
                fn = tc.get("function") or {}
                if fn.get("name") and not st["name"]:
                    st["name"] = fn["name"]
                arg_piece = fn.get("arguments")
                if arg_piece is None:
                    arg_piece = ""
                st["chunks"].append(arg_piece)
                if arg_piece == "" and len(sample_empty_sse) < 5:
                    sample_empty_sse.append(tc)

    for idx in sorted(per_tc):
        st = per_tc[idx]
        chunks = st["chunks"]
        ne = [c for c in chunks if c != ""]
        empty = len(chunks) - len(ne)
        seen_ne = False
        first_empty_after_ne = None
        for i, c in enumerate(chunks):
            if c != "":
                seen_ne = True
            elif seen_ne and first_empty_after_ne is None:
                first_empty_after_ne = i
        ne_after_empty = (
            any(c != "" for c in chunks[first_empty_after_ne:])
            if first_empty_after_ne is not None
            else False
        )
        joined = "".join(chunks)
        summary["tool_calls"].append({
            "index": idx,
            "name": st["name"],
            "total_chunks": len(chunks),
            "non_empty_chunks": len(ne),
            "empty_chunks": empty,
            "non_empty_after_empty": ne_after_empty,
            "tail_non_empty": ne[-5:],
            "joined_arguments": joined,
            **_analyze_tool_args(joined),
        })
    summary["sample_empty_sse_tool_call_deltas"] = sample_empty_sse
    return summary


def main():
    cfg = runtime.provider()
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = runtime.BASE / "runs" / f"gateway-stream-probe-{ts}"
    out_dir.mkdir(parents=True, exist_ok=True)

    results = []
    total_tokens = 0
    for name, stream, prompt in CASES:
        res = run_case(
            cfg["DEEPSEEK_BASE_URL"],
            cfg["DEEPSEEK_API_KEY"],
            cfg["DEEPSEEK_MODEL"],
            name,
            stream,
            prompt,
            out_dir,
        )
        results.append(res)
        if isinstance(res.get("usage"), dict) and isinstance(res["usage"].get("total_tokens"), int):
            total_tokens += res["usage"]["total_tokens"]

    report = {
        "model": cfg["DEEPSEEK_MODEL"],
        "base_url": cfg["DEEPSEEK_BASE_URL"],
        "requests": len(results),
        "total_tokens": total_tokens,
        "cases": results,
    }
    (out_dir / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"PROBE_DIR={out_dir}")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
