"""E1-01 轨迹经验提取

PEM extraction pilot. prepare is offline. run sends one sample, batch up to two."""
import argparse
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import time
from experiments.common import trace_io

from experiments.common.paths import BASE
DSH = Path("/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh")
SAMPLE = "019e13e3-8790-728a-bda9-a773590751bf"
SOURCE_HASH = "d2646f99517329a668b40e1c64e6930728e95f8ec7d56d44626bafbdb62a2b51"


def dump(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def catalog(root):
    # Index only original records. No QA, generated answers, staging copies or Parquet.
    files = list((root / "pi-web/_upload_staging").glob("2026*.jsonl"))
    files += list((root / "agent-traces/sessions").glob("*/*.jsonl"))
    files += list((root / "agent-traces/sessions/opencode").glob("*.json"))
    seen = set()
    for path in sorted(files):
        source = path.relative_to(root)
        harness = "pi" if source.parts[0] == "pi-web" else path.parent.name
        raw = path.read_bytes()
        if harness == "opencode":
            sid = json.loads(raw)["info"]["id"]
        elif harness == "cursor":
            sid = path.stem.split("-")[0]  # filename prefix only
        elif harness == "claude_code":
            ids = {d["sessionId"] for d in map(json.loads, raw.splitlines()) if d.get("sessionId")}
            if len(ids) != 1:
                raise ValueError(f"Ambiguous session in {source}")
            sid = ids.pop()
        else:
            sid = json.loads(raw.partition(b"\n")[0])["id"]
        if (harness, sid) in seen:
            raise ValueError(f"Duplicate session in {source}")
        seen.add((harness, sid))
        yield dict(source=str(source), harness=harness, session_id=sid, sha256=sha256(raw).hexdigest())


def pi_turn(raw):
    # Only an unbranched, single-user turn is supported in this pilot.
    events, pending = [], {}
    previous = None
    for line, entry in enumerate(map(json.loads, raw.splitlines()), 1):
        if entry["type"] == "session":
            continue
        if entry.get("parentId") != previous:
            raise ValueError("Branched session needs explicit branch selection")
        previous = entry["id"]
        if entry["type"] != "message":
            continue
        msg = entry["message"]
        role = msg["role"]
        for i, part in enumerate(msg["content"], 1):
            eid = f"L{line}.{i}"
            event = {"id": eid, "role": role}
            if part["type"] == "toolCall":
                event.update(role="call", tool=part["name"])
                pending[part["id"]] = eid
                text = json.dumps(part["arguments"], ensure_ascii=False)
            elif part["type"] == "text":
                text = part["text"]
                if role == "toolResult":
                    event.update(role="result", tool=msg["toolName"], error=msg["isError"],
                                 call=pending.pop(msg["toolCallId"]))
            else:
                continue  # don't export model reasoning or binary payloads
            text = text.replace("/Users/woxqaq/pi-web", "<repo>")
            if len(text) > 1800:
                event["truncated"] = True
                text = text[:900] + "\n[…截断…]\n" + text[-900:]
            event["text"] = text
            events.append(event)
    if pending or sum(e["role"] == "user" for e in events) != 1:
        raise ValueError("Expected a single user turn with paired tool events")
    return events


def prepare(root, target):
    index = list(catalog(root))
    item = next(i for i in index if i["harness"] == "pi" and i["session_id"] == SAMPLE)
    raw = (root / item["source"]).read_bytes()
    if sha256(raw).hexdigest() != SOURCE_HASH:
        raise ValueError("Pilot source changed")
    events = pi_turn(raw)
    target.mkdir(exist_ok=False)
    dump(target / "index.json", index)
    dump(target / "sample.json", {**item, "split": "development", "events": events})
    with (target / "sample.sha256").open("x", encoding="ascii") as stream:
        stream.write(sha256((target / "sample.json").read_bytes()).hexdigest() + "\n")
    print("Indexed", dict(Counter(i["harness"] for i in index)))
    print("Pilot", dict(Counter(e["role"] for e in events)))


def check(condition, message):
    if not condition:
        raise ValueError(message)


def quote_matches(event, quote):
    if not isinstance(quote, str) or not quote.strip():
        return False
    if quote in event["text"]:
        return True
    # A call's text is itself JSON. Accept an exact decoded argument, e.g.
    # command with literal double quotes. Never unescape prose or tool output.
    if event["role"] != "call" or event.get("truncated"):
        return False
    try:
        arguments = json.loads(event["text"])
    except json.JSONDecodeError:
        return False
    return isinstance(arguments, dict) and quote in arguments.values()


class MissingPair(ValueError):
    """The model did not cite both sides of a tool interaction."""


def validate(reply, events, *, review_links=None, version="v1"):
    data = json.loads(reply)
    check(isinstance(data, dict) and set(data) == {"candidates"}, "Expected candidates object")
    items = data["candidates"]
    check(isinstance(items, list) and len(items) <= 2, "Expected zero to two candidates")
    lookup = {e["id"]: e for e in events}
    check(len(lookup) == len(events), "Duplicate event ID")
    order = {key: index for index, key in enumerate(lookup)}
    strings = {"title", "when", "expectedEffect"}
    arrays = {"preconditions", "unless", "content", "checks"}
    for number, item in enumerate(items, 1):
        evidence_key = "evidence_ids" if version == "v4" else "evidence"
        check(isinstance(item, dict) and set(item) == {"record", evidence_key}, "Bad candidate")
        rec = item["record"]
        check(isinstance(rec, dict) and set(rec) == strings | arrays | {"kind"}, "Bad fields")
        check(rec["kind"] in ("workflow", "strategy", "pitfall"), "Unknown kind")
        for key in arrays:
            check(isinstance(rec[key], list), f"Invalid {key}")
        check(rec["content"] and rec["checks"], "Missing procedure or check")
        texts = [rec[k] for k in strings] + [v for k in arrays for v in rec[k]]
        check(all(isinstance(t, str) and t.strip() for t in texts), "Blank or non-text value")
        if version == "v4":
            item["links_from_trace"] = trace_io.resolve_evidence(item["evidence_ids"], lookup)
            continue
        evidence = item["evidence"]
        check(isinstance(evidence, list), "Expected evidence list")
        cited = set()
        for ref in evidence:
            check(isinstance(ref, dict) and set(ref) == {"event", "quote"}, "Bad reference")
            eid, quote = ref["event"], ref["quote"]
            check(isinstance(eid, str) and eid in lookup, "Unknown event")
            check(quote_matches(lookup[eid], quote), f"Quote not found in {eid}")
            cited.add(eid)
        results = [lookup[k] for k in sorted(cited, key=order.get) if lookup[k]["role"] == "result"]
        for event in results:
            call = lookup.get(event.get("call"))
            check(call is not None and call["role"] == "call"
                  and call.get("tool") and call["tool"] == event.get("tool")
                  and order[call["id"]] < order[event["id"]], "Invalid tool link")
        if not any(event["call"] in cited for event in results):
            # Strict validation never credits a link supplied by the program.
            if review_links is None or not results or any(lookup[k]["role"] == "call" for k in cited):
                raise MissingPair("Missing call/result pair")
            for event in results:
                review_links.append({"candidate": number, "result": event["id"],
                                     "call": event["call"], "tool": event["tool"]})
    return data


def parse_stream(stream):
    final, usage, calls = [], [], []
    for line in stream.splitlines():
        obj = json.loads(line)
        if obj["type"] == "final":
            final.append(obj)
        elif obj["type"] == "tool_call":
            calls.append(obj.get("tool"))
        elif obj.get("phase") == "step_end":
            usage.append(obj.get("usage"))
    return {"final": final, "usage": usage, "tools": calls}


def extract(stream, events, folder, *, version="v1"):
    response = parse_stream(stream)
    dump(folder / "response.json", response)
    result = validate_response(response, events, version=version)
    dump(folder / "candidates.json", result)
    return len(result["candidates"])


def response_text(response):
    check(response["tools"] == [], "Unexpected tool use")
    final = response["final"]
    check(len(final) == 1 and isinstance(final[0].get("text"), str), "Missing final response")
    reason = final[0].get("reason")
    check(reason is None or reason.get("kind") == "completed", "Incomplete DSH response")
    text = final[0]["text"].strip()
    fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.S)
    return fence[1] if fence else text


def validate_response(response, events, *, review_links=None, version="v1"):
    return validate(response_text(response), events, review_links=review_links, version=version)


PROMPTS = {"v1": "prompt.zh.txt", "v2": "prompt.v2.zh.txt", "v3": "prompt.v3.zh.txt",
           "v4": "prompt.v4.zh.txt"}
BATCH_PLANS = {"v2": ("pilot02", "cases.json", 2), "v3": ("pilot02", "cases.v3.json", 1),
               "v4": ("pilot03", "cases.json", 1)}


def headless_env():
    # Keep the gateway credentials scoped to this subprocess, including in zsh.
    path = BASE / ".env.local"
    names = {"DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "DEEPSEEK_MODEL"}
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        if key in names and value.strip():
            values[key] = value.strip()
    if values.keys() != names:
        raise ValueError("Incomplete experiments/.env.local; refusing to use shell defaults")
    return {**os.environ, **values}


def run(version="v1"):
    env = headless_env()
    path = BASE / "datasets/pilot01/sample.json"
    raw = path.read_bytes()
    check(sha256(raw).hexdigest() == (BASE / "datasets/pilot01/sample.sha256").read_text().strip(),
          "Prepared input changed")
    prompt = (BASE / "extraction" / PROMPTS[version]).read_text(encoding="utf-8")
    return submit(raw, version, prompt, env, "pilot01")


def task_text(prompt, sample):
    # Native IDs and inferred links stay local. The frozen pilot keeps the v3 event view.
    events = sample["events"]
    if sample.get("format") == "normalized-v1":
        events = [{k: v for k, v in event.items() if k not in ("node", "key", "link", "result", "status")}
                  for event in events]
    return prompt + "\n历史轨迹 JSON\n" + json.dumps(events, ensure_ascii=False)


def prepare_v4(root, target):
    """Pin the same reviewed diagnostic sample and preserve the v3 input view."""
    previous = BASE / "datasets/pilot02"
    case, = json.loads((previous / "cases.v3.json").read_bytes())["cases"]
    old = (previous / case["file"]).read_bytes()
    check(sha256(old).hexdigest() == case["sha256"], "Prior sample changed")
    sample = json.loads(old)
    normalized = trace_io.load_trace(root, sample)["events"]
    check(len(normalized) == len(sample["events"]), "Event count changed")
    events = []
    for prior, event in zip(sample["events"], normalized):
        text = re.sub("woxqaq", "<owner>", event["text"], flags=re.I)
        check(text == prior["text"] and event["role"] == prior["role"]
              and event["id"] == prior["id"], "Unexpected source event")
        if prior["role"] == "result":
            check(event["call"] == prior["call"] and event["status"] == ("error" if prior["error"] else "ok"),
                  "Source tool result changed")
        events.append({**prior, **{k: event[k] for k in ("node","key","link","result","status") if k in event}})
    prepared = {**sample, "format": "normalized-v1", "events": events}
    check(task_text("", prepared) == task_text("", sample), "Model-visible events changed")
    target.mkdir(exist_ok=False)
    path = target / case["file"]
    dump(path, prepared)
    dump(target / "cases.json", {"prompt": "v4",
        "prompt_sha256": sha256((BASE / "extraction" / PROMPTS["v4"]).read_bytes()).hexdigest(),
        "cases": [{"file": path.name, "sha256": sha256(path.read_bytes()).hexdigest()}]})


def headless_command():
    return [str(DSH), "headless", "--patch", str(BASE / "common/no-tools.patch.yml"),
            "--patch", str(BASE / "common/provider.patch.yml"), "--json",
            "--permission-mode", "read-only", "--approval-policy", "never", "-"]


def submit(raw, version, prompt, env, group):
    sample = json.loads(raw)
    task = task_text(prompt, sample)
    folder = BASE / "runs" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    work = folder / "workspace"
    work.mkdir(parents=True)
    print("结果目录", folder, flush=True)
    cmd = headless_command()
    meta = dict(session=sample["session_id"], source_sha256=sample["sha256"], group=group,
                configured_provider="pem-gateway", configured_model=env["DEEPSEEK_MODEL"],
                prompt_version=version, prompt_sha256=sha256(prompt.encode()).hexdigest(),
                sample_sha256=sha256(raw).hexdigest(),
                input_sha256=sha256(task.encode()).hexdigest(), input_chars=len(task))
    start = time.monotonic()
    try:
        proc = subprocess.run(cmd, cwd=work, env=env, input=task, capture_output=True,
                              encoding="utf-8", timeout=180)
        meta["returncode"] = proc.returncode
        if proc.returncode:
            # Keep CLI diagnostics local. Do not print or retain thinking events.
            key = env["DEEPSEEK_API_KEY"]
            dump(folder / "failure.json", {"stderr_tail": proc.stderr.replace(key, "[redacted]")[-1600:],
                 "errors": [line.replace(key, "[redacted]")[:1600] for line in proc.stdout.splitlines()
                            if re.match(r'^\{\s*"type"\s*:\s*"error"', line)]})
            raise ValueError(f"DSH exited {proc.returncode}")
        n = extract(proc.stdout, sample["events"], folder, version=version)
        meta.update(status="checked", count=n)
        print(f"结构与证据引用检查通过，候选经验 {n} 条。")
    except MissingPair as exc:
        meta.update(status="failed", error=str(exc))
        try:
            recheck(folder, meta, raw, prompt)
        except (ValueError, KeyError, TypeError, OSError) as problem:
            raise SystemExit("缺少成对的工具调用和结果引用，无法自动关联。请保留结果目录。") from problem
        print("原响应缺少成对引用。轨迹关联已另存供复核，未计入通过。")
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        meta.update(status="failed", error=str(exc)[:300])
        why = failure_reason(exc)
        raise SystemExit(f"本次未通过（{why}）。请保留结果目录，无需重试。") from exc
    finally:
        meta["elapsed_ms"] = round((time.monotonic() - start) * 1000)
        dump(folder / "run.json", meta)
    return meta


def failure_reason(exc):
    if isinstance(exc, MissingPair):
        return "缺少成对的工具调用和结果引用"
    if isinstance(exc, json.JSONDecodeError):
        return f"JSON 格式错误，行 {exc.lineno} 列 {exc.colno}"
    if isinstance(exc, ValueError):
        return str(exc)[:120]
    return type(exc).__name__


def recheck(folder, meta, raw, prompt):
    """Reuse a completed model response. Leave the original failure record intact."""
    sample = json.loads(raw)
    check(meta.get("returncode") == 0 and meta["session"] == sample["session_id"]
          and meta["source_sha256"] == sample["sha256"]
          and meta["sample_sha256"] == sha256(raw).hexdigest()
          and meta["input_sha256"] == sha256(task_text(prompt, sample).encode()).hexdigest(),
          "Saved run does not match pilot input")
    saved = (folder / "response.json").read_bytes()
    response = json.loads(saved)
    check(len(response["final"]) == 1 and
          (response["final"][0].get("reason") or {}).get("kind") == "completed",
          "Cannot recover incomplete run")
    links = []
    result = validate_response(response, sample["events"], review_links=links,
                               version=meta.get("prompt_version", "v1"))
    target = folder / "recheck"
    target.mkdir(exist_ok=True)
    audit = {"status": "needs_review" if links else "checked", "count": len(result["candidates"]),
             "original_error": meta["error"], "model_calls": 0,
             "response_sha256": sha256(saved).hexdigest()}
    if links:
        audit["links_from_trace"] = links
    output = "review-only.json" if links else "candidates.json"
    for name, data in [(output, result), ("validation.json", audit)]:
        path = target / name
        if path.exists():
            check(json.loads(path.read_bytes()) == data, "Conflicting recheck data")
        else:
            dump(path, data)
    return None if links else len(result["candidates"])


def batch(offline=False, version="v2"):
    group, filename, size = BATCH_PLANS[version]
    root = BASE / "datasets" / group
    plan = json.loads((root / filename).read_bytes())
    check(plan["prompt"] == version, "Batch prompt version mismatch")
    prompt = (BASE / "extraction" / PROMPTS[version]).read_text(encoding="utf-8")
    check(sha256(prompt.encode()).hexdigest() == plan["prompt_sha256"], "Prompt changed")
    check(len(plan["cases"]) == size, "Unexpected pilot case count")
    samples = {}
    for case in plan["cases"]:
        check(re.fullmatch(r"[0-9a-f-]{36}\.json", case["file"]), "Invalid case name")
        raw = (root / case["file"]).read_bytes()
        digest = sha256(raw).hexdigest()
        check(digest == case["sha256"], "Pilot case changed")
        check(json.loads(raw)["session_id"] + ".json" == case["file"], "Session mismatch")
        samples[digest] = raw
    check(len(samples) == size, "Duplicate case")
    env = headless_env()
    completed = set()
    pending_review = set()
    for file in (BASE / "runs").glob("*/run.json"):
        meta = json.loads(file.read_bytes())
        digest = meta.get("sample_sha256")
        if (meta.get("group") != group or digest not in samples
                or meta.get("prompt_sha256") != plan["prompt_sha256"]
                or meta.get("configured_provider") != "pem-gateway"
                or meta.get("configured_model") != env["DEEPSEEK_MODEL"]):
            continue
        if meta.get("status") == "checked" and (file.parent / "candidates.json").is_file():
            completed.add(digest)
        elif meta.get("status") == "failed" and (file.parent / "response.json").is_file():
            try:
                count = recheck(file.parent, meta, samples[digest], prompt)
            except (ValueError, KeyError, TypeError) as exc:
                raise SystemExit(f"{file.parent.name} 复核失败（{failure_reason(exc)}），未重新调用模型。") from exc
            if count is None:
                pending_review.add(digest)
                continue
            print(f"{file.parent.name} 离线复核通过，候选经验 {count} 条。")
            completed.add(digest)
    for i, (digest, raw) in enumerate(samples.items(), 1):
        if digest in completed:
            print(f"{i}/{size} 已完成，跳过。")
            continue
        if digest in pending_review:
            print(f"{i}/{size} 原响应缺少成对引用，已按轨迹关联供复核。未计入通过，跳过重复提交。")
            continue
        if offline:
            print(f"{i}/{size} 待运行，离线模式不提交。")
            continue
        print(f"{i}/{size} 提交新会话。", flush=True)
        submit(raw, version, prompt, env, group)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="action", required=True)
    sub.add_parser("prepare").add_argument("root", type=Path)
    sub.add_parser("prepare-v4").add_argument("root", type=Path)
    sub.add_parser("run").add_argument("--prompt", choices=("v1", "v2", "v3"), default="v1")
    sub.add_parser("audit", help="Offline adapter audit of frozen sources").add_argument("root", type=Path)
    batch_cli = sub.add_parser("batch", help="v2: both cases, v3/v4: diagnostic case only")
    batch_cli.add_argument("--prompt", choices=BATCH_PLANS, default="v2")
    batch_cli.add_argument("--offline", action="store_true", help="Check saved responses without submitting tasks")
    args = cli.parse_args()
    if args.action == "prepare":
        prepare(args.root, BASE / "datasets/pilot01")
    elif args.action == "prepare-v4":
        prepare_v4(args.root, BASE / "datasets/pilot03")
    elif args.action == "audit":
        index = json.loads((BASE / "datasets/pilot01/index.json").read_bytes())
        print(json.dumps(trace_io.audit(args.root, index)["by_harness"], indent=2))
    elif args.action == "batch":
        batch(offline=args.offline, version=args.prompt)
    else:
        run(args.prompt)
