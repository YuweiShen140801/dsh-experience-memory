"""Deterministic redaction for event text before model submission."""
from __future__ import annotations

import json
import re

# Replace high-confidence secrets/contact identifiers while preserving surrounding code.
RULES = (
    (re.compile(r"(?i)\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-)[-A-Za-z0-9_]{12,}\b"), "[REDACTED_SECRET]"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer [REDACTED_SECRET]"),
    (re.compile(r"""(?i)(\b(?:[\w-]+[_-])?(?:password|passwd|pwd|token|api[_ -]?key|secret)["']?\s*[:=]\s*)(["'])([^\r\n]*?)\2"""), r"\1\2[REDACTED_SECRET]\2"),
    (re.compile(r"""(?i)(\b(?:[\w-]+[_-])?(?:password|passwd|pwd|token|api[_ -]?key|secret)["']?\s*[:=]\s*)([^\s,'" ;}]{4,})"""), r"\1[REDACTED_SECRET]"),
    (re.compile(r"(?i)\bwoxqaq\b"), "[REDACTED_USER]"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
    (re.compile(r"(?<!\w)(?:\+?\d[\d(). -]{7,}\d)(?!\w)"), "[REDACTED_PHONE]"),
    (re.compile(r"(?i)(/Users/|/home/)[^/\s:'\"]+"), r"\1[REDACTED_USER]"),
)


def redact(text: str) -> str:
    """Redact common credentials and personal identifiers without altering code structure."""
    if not isinstance(text, str):
        raise TypeError("text must be str")
    for pattern, replacement in RULES:
        text = pattern.sub(replacement, text)
    return text


def make_event(eid, role, text, **fields):
    event = dict(id=eid, role=role, **fields)
    if not isinstance(text, str):
        text = json.dumps(text, ensure_ascii=False)
    if len(text) > 1800:
        event["truncated"] = True
        text = text[:900] + "\n[…截断…]\n" + text[-900:]
    event["text"] = text
    return event


def resolve_evidence(ids, lookup):
    """v4 accepts result IDs only. Return auditable references without copying raw logs."""
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
        raise ValueError("Expected nonempty evidence_ids")
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate evidence ID")
    links = []
    for eid in ids:
        result = lookup.get(eid)
        if not result or result["role"] != "result" or not isinstance(result.get("text"), str) or not result["text"].strip():
            raise ValueError("Expected visible tool result ID")
        if result.get("status") not in ("ok", "error", "rejected", "unknown"):
            raise ValueError("Invalid tool result status")
        call = lookup.get(result.get("call"))
        if (not call or call["role"] != "call" or not call.get("tool")
                or call["tool"] != result.get("tool") or call.get("result") != eid
                or call.get("link") != "paired" or result.get("link") != "paired"
                or not call.get("key") or result.get("key") != call["key"]):
            raise ValueError("Missing or ambiguous tool link")
        links.append(dict(event=eid, call=call["id"], tool=call["tool"],
                          status=result["status"], truncated=bool(call.get("truncated") or result.get("truncated"))))
    return links


def check(condition, message):
    if not condition:
        raise ValueError(message)


def response_text(response):
    check(response["tools"] == [], "Unexpected tool use")
    final = response["final"]
    check(len(final) == 1 and isinstance(final[0].get("text"), str), "Missing final response")
    reason = final[0].get("reason")
    check(reason is None or reason.get("kind") == "completed", "Incomplete DSH response")
    text = final[0]["text"].strip()
    fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.S)
    return fence[1] if fence else text


def validate(reply, events):
    data = json.loads(reply)
    check(isinstance(data, dict) and set(data) == {"candidates"}, "Expected candidates object")
    items = data["candidates"]
    check(isinstance(items, list) and len(items) <= 2, "Expected zero to two candidates")
    lookup = {e["id"]: e for e in events}
    check(len(lookup) == len(events), "Duplicate event ID")
    strings = {"title", "when", "expectedEffect"}
    arrays = {"preconditions", "unless", "content", "checks"}
    for item in items:
        check(isinstance(item, dict) and set(item) == {"record", "evidence_ids"}, "Bad candidate")
        rec = item["record"]
        check(isinstance(rec, dict) and set(rec) == strings | arrays | {"kind"}, "Bad fields")
        check(rec["kind"] in ("workflow", "strategy", "pitfall"), "Unknown kind")
        for key in arrays:
            check(isinstance(rec[key], list), f"Invalid {key}")
        check(rec["content"] and rec["checks"], "Missing procedure or check")
        texts = [rec[k] for k in strings] + [v for k in arrays for v in rec[k]]
        check(all(isinstance(t, str) and t.strip() for t in texts), "Blank or non-text value")
        item["links_from_trace"] = resolve_evidence(item["evidence_ids"], lookup)
    return data


def task_text(prompt, events):
    # Keep native tool IDs and inferred links local.
    visible = [{k: v for k, v in event.items() if k not in ("node", "key", "link", "result", "status")}
               for event in events]
    return prompt + "\n历史轨迹 JSON\n" + json.dumps(visible, ensure_ascii=False)
