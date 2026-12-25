"""Offline trace adapters. IDs are local to one source file. Never execute trace data."""
import json
from collections import Counter, defaultdict
from hashlib import sha256


def text_of(content):
    if isinstance(content, str):
        return content
    return "\n".join(t["text"] for t in content or [] if t.get("type") == "text")


def make_event(eid, role, text, **fields):
    event = dict(id=eid, role=role, **fields)
    if not isinstance(text, str):
        text = json.dumps(text, ensure_ascii=False)
    text = text.replace("/Users/woxqaq/pi-web", "<repo>")
    if len(text) > 1800:
        event["truncated"] = True
        text = text[:900] + "\n[…截断…]\n" + text[-900:]
    event["text"] = text
    return event


def result_status(error, text):
    if error is True:
        if "user rejected" in text.lower() or "user provided the following reason for the rejection" in text.lower():
            return "rejected"
        return "error"
    return "ok" if error is False else "unknown"


def jsonl_events(raw, harness, parents):
    pi = harness == "pi"
    for line, row in enumerate(map(json.loads, raw.splitlines()), 1):
        node = row.get("id" if pi else "uuid")
        if node:
            parents[node] = row.get("parentId" if pi else "parentUuid")
        msg = row.get("message")
        if not isinstance(msg, dict):
            continue
        role = msg.get("role", row.get("role"))
        parts = msg.get("content", [])
        if isinstance(parts, str):
            parts = [{"type": "text", "text": parts}]
        if pi and role == "toolResult":
            text = text_of(parts)
            yield make_event(f"L{line}.1", "result", text, node=node, tool=msg.get("toolName"),
                             key=msg.get("toolCallId"), status=result_status(msg.get("isError"), text))
            continue
        if role not in ("user", "assistant"):
            continue
        for pos, part in enumerate(parts, 1):
            eid = f"L{line}.{pos}"
            kind = part.get("type")
            if kind == ("toolCall" if pi else "tool_use"):
                yield make_event(eid, "call", part["arguments" if pi else "input"],
                                 node=node, tool=part["name"], key=part.get("id"))
            elif not pi and kind == "tool_result":
                text = text_of(part.get("content"))
                yield make_event(eid, "result", text, node=node, key=part.get("tool_use_id"),
                                 status=result_status(part.get("is_error"), text))
            elif kind == "text" and not row.get("isMeta"):
                yield make_event(eid, role, part["text"], node=node)
            # No image, reasoning, system or extension payloads.


def opencode_events(raw):
    for line, msg in enumerate(json.loads(raw)["messages"], 1):
        role = msg["info"]["role"]
        for pos, part in enumerate(msg["parts"], 1):
            eid = f"M{line}.{pos}"
            if part["type"] == "text" and role in ("assistant", "user"):
                yield make_event(eid, role, part["text"])
            elif part["type"] == "tool":
                state = part["state"]
                args = dict(key=part.get("callID"), tool=part["tool"])
                yield make_event(eid + ".call", "call", state.get("input", {}), **args)
                status = state.get("status")
                if status in ("completed", "error"):
                    field = "error" if status == "error" else "output"
                    if field in state:
                        yield make_event(eid + ".result", "result", state[field],
                                         status="error" if status == "error" else "ok", **args)


def is_ancestor(ancestor, node, parents):
    if not ancestor or not node:
        return False
    visited = set()
    while node and node not in visited:
        visited.add(node)
        node = parents.get(node)
        if node == ancestor:
            return True
    return False


def normalize(raw, harness):
    """Keep source order and branch metadata. Pair by unique native ID, never by proximity."""
    if harness not in ("pi", "claude_code", "cursor", "opencode"):
        raise ValueError("Unknown harness")
    parents = {}
    events = list(opencode_events(raw) if harness == "opencode" else jsonl_events(raw, harness, parents))
    by_key = defaultdict(list)
    for event in events:
        if event["role"] in ("call", "result"):
            event["link"] = "unpaired"
            if event.get("key"):
                by_key[event["key"]].append(event)
    for group in by_key.values():
        calls = [e for e in group if e["role"] == "call"]
        results = [e for e in group if e["role"] == "result"]
        if len(calls) != 1 or len(results) != 1:
            continue
        call, result = calls[0], results[0]
        if result.get("tool") and result["tool"] != call["tool"]:
            continue
        if harness in ("pi", "claude_code") and not is_ancestor(call["node"], result["node"], parents):
            continue
        call.update(result=result["id"], link="paired")
        result.update(call=call["id"], tool=call["tool"], link="paired")
    return {"events": events, "parents": parents}


def load_trace(root, item):
    raw = (root / item["source"]).read_bytes()
    if sha256(raw).hexdigest() != item["sha256"]:
        raise ValueError(f"Source changed: {item['source']}")
    return normalize(raw, item["harness"])


def audit(root, index):
    counts = defaultdict(Counter)
    sessions = []
    for item in index:
        trace = load_trace(root, item)
        events = trace["events"]
        positions = {e["id"]: i for i, e in enumerate(events)}
        if len(positions) != len(events):
            raise ValueError("Duplicate event ID")
        calls = [e for e in events if e["role"] == "call"]
        results = [e for e in events if e["role"] == "result"]
        pairs = [e for e in results if e.get("call")]
        row = dict(sessions=1, calls=len(calls), results=len(results), pairs=len(pairs),
                   unpaired_calls=len(calls)-len(pairs), unpaired_results=len(results)-len(pairs),
                   reversed_pairs=sum(positions[e["id"]] < positions[e["call"]] for e in pairs),
                   no_text=sum(not e["text"].strip() for e in pairs))
        counts[item["harness"]].update(row)
        sessions.append({**item, **row})
    return {"by_harness": dict(counts), "sessions": sessions}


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
