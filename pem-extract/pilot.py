"""PEM extraction pilot. prepare is offline. run sends one sample, batch up to two."""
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

BASE = Path(__file__).resolve().parent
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


def validate(reply, events):
    data = json.loads(reply)
    check(isinstance(data, dict) and set(data) == {"candidates"}, "Expected candidates object")
    items = data["candidates"]
    check(isinstance(items, list) and len(items) <= 2, "Expected zero to two candidates")
    lookup = {e["id"]: e for e in events}
    strings = {"title", "when", "expectedEffect"}
    arrays = {"preconditions", "unless", "content", "checks"}
    for item in items:
        check(isinstance(item, dict) and set(item) == {"record", "evidence"}, "Bad candidate")
        rec = item["record"]
        check(isinstance(rec, dict) and set(rec) == strings | arrays | {"kind"}, "Bad fields")
        check(rec["kind"] in ("workflow", "strategy", "pitfall"), "Unknown kind")
        for key in arrays:
            check(isinstance(rec[key], list), f"Invalid {key}")
        check(rec["content"] and rec["checks"], "Missing procedure or check")
        texts = [rec[k] for k in strings] + [v for k in arrays for v in rec[k]]
        check(all(isinstance(t, str) and t.strip() for t in texts), "Blank or non-text value")
        evidence = item["evidence"]
        check(isinstance(evidence, list), "Expected evidence list")
        cited = set()
        for ref in evidence:
            check(isinstance(ref, dict) and set(ref) == {"event", "quote"}, "Bad reference")
            eid, quote = ref["event"], ref["quote"]
            check(isinstance(eid, str) and eid in lookup, "Unknown event")
            check(isinstance(quote, str) and quote.strip() and quote in lookup[eid]["text"],
                  f"Quote not found in {eid}")
            cited.add(eid)
        check(any(lookup[k].get("call") in cited for k in cited), "Missing call/result pair")
    return data


def extract(stream, events, folder):
    final, usage, calls = [], [], []
    for line in stream.splitlines():
        obj = json.loads(line)
        if obj["type"] == "final":
            final.append(obj)
        elif obj["type"] == "tool_call":
            calls.append(obj.get("tool"))
        elif obj.get("phase") == "step_end":
            usage.append(obj.get("usage"))
    dump(folder / "response.json", {"final": final, "usage": usage, "tools": calls})
    check(not calls, "Unexpected tool use")
    check(len(final) == 1 and isinstance(final[0].get("text"), str), "Missing final response")
    text = final[0]["text"].strip()
    fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.S)
    result = validate(fence[1] if fence else text, events)
    dump(folder / "candidates.json", result)
    return len(result["candidates"])


PROMPTS = {"v1": "prompt.zh.txt", "v2": "prompt.v2.zh.txt"}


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
        raise ValueError("Incomplete pem-extract/.env.local; refusing to use shell defaults")
    return {**os.environ, **values}


def run(version="v1"):
    env = headless_env()
    path = BASE / "pilot01/sample.json"
    raw = path.read_bytes()
    check(sha256(raw).hexdigest() == (BASE / "pilot01/sample.sha256").read_text().strip(),
          "Prepared input changed")
    prompt = (BASE / PROMPTS[version]).read_text(encoding="utf-8")
    return submit(raw, version, prompt, env, "pilot01")


def submit(raw, version, prompt, env, group):
    sample = json.loads(raw)
    task = prompt + "\n历史轨迹 JSON\n" + json.dumps(sample["events"], ensure_ascii=False)
    folder = BASE / "runs" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    work = folder / "workspace"
    work.mkdir(parents=True)
    print("结果目录", folder, flush=True)
    cmd = [str(DSH), "headless", "--patch", str(BASE / "no-tools.patch.yml"),
           "--patch", str(BASE / "provider.patch.yml"), "--json",
           "--permission-mode", "read-only", "--approval-policy", "never", "-"]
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
        n = extract(proc.stdout, sample["events"], folder)
        meta.update(status="checked", count=n)
        print(f"结构与证据引用检查通过，候选经验 {n} 条。")
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        meta.update(status="failed", error=str(exc)[:300])
        raise SystemExit("本次未通过，请保留结果目录，无需重试。") from exc
    finally:
        meta["elapsed_ms"] = round((time.monotonic() - start) * 1000)
        dump(folder / "run.json", meta)
    return meta


def batch():
    root = BASE / "pilot02"
    plan = json.loads((root / "cases.json").read_bytes())
    version = plan["prompt"]
    prompt = (BASE / PROMPTS[version]).read_text(encoding="utf-8")
    check(sha256(prompt.encode()).hexdigest() == plan["prompt_sha256"], "Prompt changed")
    check(len(plan["cases"]) == 2, "Expected two pilot cases")
    samples = {}
    for case in plan["cases"]:
        check(re.fullmatch(r"[0-9a-f-]{36}\.json", case["file"]), "Invalid case name")
        raw = (root / case["file"]).read_bytes()
        digest = sha256(raw).hexdigest()
        check(digest == case["sha256"], "Pilot case changed")
        check(json.loads(raw)["session_id"] + ".json" == case["file"], "Session mismatch")
        samples[digest] = raw
    check(len(samples) == 2, "Duplicate case")
    env = headless_env()
    completed = set()
    for file in (BASE / "runs").glob("*/run.json"):
        meta = json.loads(file.read_bytes())
        if (meta.get("group") == "pilot02" and meta.get("status") == "checked"
                and meta.get("prompt_sha256") == plan["prompt_sha256"]
                and meta.get("configured_model") == env["DEEPSEEK_MODEL"]
                and (file.parent / "candidates.json").is_file()):
            completed.add(meta["sample_sha256"])
    for i, (digest, raw) in enumerate(samples.items(), 1):
        if digest in completed:
            print(f"{i}/2 已完成，跳过。")
            continue
        print(f"{i}/2 提交新会话。", flush=True)
        submit(raw, version, prompt, env, "pilot02")


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    sub = cli.add_subparsers(dest="action", required=True)
    sub.add_parser("prepare").add_argument("root", type=Path)
    sub.add_parser("run").add_argument("--prompt", choices=PROMPTS, default="v1")
    sub.add_parser("batch", help="Run the two pilot02 samples using the frozen v2 prompt")
    args = cli.parse_args()
    if args.action == "prepare":
        prepare(args.root, BASE / "pilot01")
    elif args.action == "batch":
        batch()
    else:
        run(args.prompt)
