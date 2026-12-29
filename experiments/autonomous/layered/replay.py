"""Replay layered admission offline, stage isolated layered bundles, and run 1a extraction preflight."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import urllib.request

from .. import native_pilot as native, runtime
from ..native_pilot import zstd
from ..pilot import cases

LAYERED_DIR = Path(__file__).resolve().parent
DEFAULT_PREFLIGHT_SOURCE = runtime.BASE / "runs/benefit-live-20261229T082415705591Z/A"
SOURCES = [("native-live-20261229T081149778144Z", name) for name in ("A", "B_OFF", "B_ON", "C")]
SOURCES.append(("benefit-live-20261229T082415705591Z", "A"))


def scrub(text):
    return re.sub(r"/(Users|home)/[^/\s]+", r"/\1/<user>", text)


def load(root):
    trace = dict(results=[], scope="offline", turn=1, private=False)
    calls = {}

    def text(content):
        return "\n".join(b["text"] for b in content if b.get("type") == "text")

    with zstd.open(next(root.rglob("*.zstd")), "rt", encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            kind, d = row["type"], row.get("data")
            if kind == "user/message":
                source = d["source"]["kind"]
                if source == "user":
                    trace["query"] = scrub(text(d["content"]))
                if source == "pem-recall":
                    trace["recalled"] = True
            elif kind == "assistant/message":
                trace["answer"] = scrub(text(d["message"]["content"]))
            elif kind == "tool/call":
                calls[d["callId"]] = d
            elif kind == "tool/result":
                msg = d["message"]
                call = calls.pop(msg["toolCallId"])
                assert call["step"] == d["step"] and isinstance(msg["isError"], bool)
                trace["results"].append(dict(
                    id=f"r{len(trace['results'])+1}",
                    tool=call["name"],
                    step=d["step"],
                    args=scrub(json.dumps(call["arguments"], ensure_ascii=False)),
                    output=scrub(text(msg["content"])),
                    ok=not msg["isError"],
                ))
    assert not calls
    return trace


def stage_layered(lab):
    """Create an isolated PEM bundle using layered policy.mjs without modifying plugin/."""
    bundle = native.stage(lab)
    shutil.copyfile(LAYERED_DIR / "policy.mjs", bundle / "autonomous/policy.mjs")
    learn_text = (LAYERED_DIR / "learn.js").read_text()
    learn_text = re.sub(r"ctx\.logger\.(info|warn)\(", "console.error(", learn_text)
    (bundle / "autonomous/learn.js").write_text(learn_text)

    schema_path = bundle / "schema.js"
    schema_text = schema_path.read_text()
    schema_target = "  evidenceCalls: z.array(nonEmptyString).min(1).optional(),"
    if schema_text.count(schema_target) != 1:
        raise RuntimeError("Unexpected plugin/schema.js layout for layered staging")
    schema_path.write_text(schema_text.replace(
        schema_target,
        schema_target + "\n  policy: nonEmptyString.optional(),\n  level: nonEmptyString.optional(),",
    ))

    recall_path = bundle / "autonomous/recall.js"
    recall_text = recall_path.read_text()
    import_target = "import { searchItems, tokenizeField, tokenizeQuery } from '../retrieval.js'"
    pool_target = (
        "    const pool = state === 'probation' ? items : items.filter(item =>\n"
        "      item.createdBy === 'automatic' && item.sourceSession && item.sourceTurn && item.evidenceCalls?.length &&\n"
        "      // v0.5.0 candidates always required a successful tool result.\n"
        "      (!item.triggerReason || ['recovery', 'verified_method'].includes(item.triggerReason)))"
    )
    if recall_text.count(import_target) != 1 or recall_text.count(pool_target) != 1:
        raise RuntimeError("Unexpected plugin/autonomous/recall.js layout for layered staging")
    recall_text = recall_text.replace(
        import_target,
        import_target + "\nimport { access } from './policy.mjs'",
    ).replace(
        pool_target,
        "    const pool = state === 'probation' ? items : items.filter(item =>\n"
        "      access({ ...item, scope: item.workspaceId }, workspaceId) !== 'none')",
    )
    recall_path.write_text(recall_text)
    return bundle


def offline_admission():
    script = """
    import {plan} from './policy.mjs'
    import fs from 'node:fs'
    const results=JSON.parse(fs.readFileSync(0,'utf8')).map(t=>{
      const p=plan(t,[])
      return {broad:plan(t,[],{conserve:false}).route,route:p.route,reason:p.reason,selected:p.evidence?.filter(r=>r.tool).map(r=>r.id)}
    })
    console.log(JSON.stringify(results))
    """
    inputs = [load(runtime.BASE / "runs" / run / case) for run, case in SOURCES]
    res = subprocess.run(["node", "--input-type=module", "-e", script], cwd=LAYERED_DIR,
                         input=json.dumps(inputs), capture_output=True, text=True, check=True)
    report = dict(paid_calls=0, independent_admission=dict(
        zip([f"{r}/{c}" for r, c in SOURCES], json.loads(res.stdout))))
    root = Path(tempfile.mkdtemp(dir=runtime.BASE / "runs", prefix="layered-"))
    native.save(root / "summary.json", report)
    print(root, report)
    return report


def preflight_extract(provider, mode, source=DEFAULT_PREFLIGHT_SOURCE):
    """Step 1a: run 1 extraction call on a frozen A trace, then check offline recall on T1-T6 + C."""
    from .. import benefit

    lab = runtime.BASE / "runs" / datetime.now(timezone.utc).strftime(f"layered-preflight-{mode}-%Y%m%dT%H%M%S%fZ")
    lab.mkdir(parents=True, mode=0o700)
    bundle = stage_layered(lab)
    trace = load(source)

    plan_script = """
    import fs from 'node:fs'
    import {plan, instruction} from './bundle/autonomous/policy.mjs'
    const trace = JSON.parse(fs.readFileSync(0, 'utf8'))
    const packet = plan(trace, [], {conserve: true})
    console.log(JSON.stringify({packet, instruction}))
    """
    planned = json.loads(subprocess.run(
        ["node", "--input-type=module", "-e", plan_script], cwd=lab,
        input=json.dumps(trace, ensure_ascii=False), capture_output=True, text=True, check=True,
    ).stdout)
    packet, system_prompt = planned["packet"], planned["instruction"]
    native.save(lab / "packet.json", dict(task=trace["query"], **packet))
    if packet.get("route") == "skip":
        report = dict(status="skipped", mode=mode, model=provider["DEEPSEEK_MODEL"],
                      source=str(source.relative_to(runtime.BASE)), packet_reason=packet.get("reason"))
        native.save(lab / "summary.json", report)
        return report

    url = provider["DEEPSEEK_BASE_URL"].rstrip("/") + "/chat/completions"
    payload = {
        "model": provider["DEEPSEEK_MODEL"],
        "max_tokens": 2048,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(dict(task=trace["query"], **packet), ensure_ascii=False)},
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {provider['DEEPSEEK_API_KEY']}",
        },
        method="POST",
    )
    start = time.monotonic()
    opener = (urllib.request.build_opener(urllib.request.ProxyHandler({}))
              if url.startswith(("http://127.0.0.1:", "http://localhost:"))
              else urllib.request.build_opener())
    with opener.open(req, timeout=90) as resp:
        raw_body = json.loads(resp.read().decode("utf-8"))
    elapsed_ms = round((time.monotonic() - start) * 1000)
    native.save(lab / "raw_response.json", raw_body)

    content = raw_body["choices"][0]["message"]["content"]
    usage = raw_body.get("usage") or {}
    tasks = [benefit.fixture(i) for i in range(len(benefit.DATA))]
    queries = [t[0] for t in tasks] + [cases()[-1][1][0]]

    eval_script = """
    import fs from 'node:fs'
    import {assess, access, toPemRecord} from './bundle/autonomous/policy.mjs'
    import {recall} from './bundle/autonomous/recall.js'
    const {packet, content, queries} = JSON.parse(fs.readFileSync(0, 'utf8'))
    const raw = content.trim().replace(/^```(?:json)?\\s*([\\s\\S]*?)\\s*```$/i, '$1')
    let parsed = null, parseError = null
    try { parsed = JSON.parse(raw) } catch (e) { parseError = String(e) }
    const level = parsed ? assess(packet, parsed) : 'none'
    let candidate = null, accessLevel = 'none', recallHits = queries.map(() => null)
    if (level !== 'none') {
      const record = toPemRecord(parsed)
      candidate = {
        itemId: 'preflight-1',
        version: 1,
        ...record,
        state: 'candidate',
        createdAt: '2026-12-29T00:00:00.000Z',
        updatedAt: '2026-12-29T00:00:00.000Z',
        createdBy: 'automatic',
        sourceSession: 'frozen-A',
        sourceTurn: 1,
        triggerReason: packet.route,
        policy: 'layered-v1',
        level,
        evidenceIds: parsed.refs,
        workspaceId: 'offline',
        reviewHistory: [],
      }
      accessLevel = access({...candidate, scope: candidate.workspaceId}, 'offline')
      recallHits = queries.map(q => recall([candidate], q, 'offline', true)?.id ?? null)
    }
    console.log(JSON.stringify({parseError, parsed, level, accessLevel, candidate, recallHits}))
    """
    evaluated = json.loads(subprocess.run(
        ["node", "--input-type=module", "-e", eval_script], cwd=lab,
        input=json.dumps(dict(packet=packet, content=content, queries=queries), ensure_ascii=False),
        capture_output=True, text=True, check=True,
    ).stdout)
    if evaluated["candidate"]:
        native.save(lab / "candidate.json", evaluated["candidate"])

    hits = evaluated["recallHits"]
    applicable_hits = sum(bool(h) for h in hits[:4])
    exception_hits = sum(bool(h) for h in hits[4:6])
    unrelated_hit = bool(hits[-1])
    ready_for_1b = (
        evaluated["accessLevel"] in ("trial", "warning", "preference")
        and applicable_hits > 0
        and not unrelated_hit
    )
    report = dict(
        status="ready_for_1b" if ready_for_1b else "blocked",
        mode=mode,
        model=provider["DEEPSEEK_MODEL"],
        source=str(source.relative_to(runtime.BASE)),
        route=packet["route"],
        selected_evidence=[e["id"] for e in packet["evidence"] if "tool" in e],
        level=evaluated["level"],
        access_level=evaluated["accessLevel"],
        parse_error=evaluated["parseError"],
        parsed=evaluated["parsed"],
        recall_preflight=dict(
            applicable=hits[:4],
            exception=hits[4:6],
            unrelated=hits[-1],
            applicable_hits=applicable_hits,
            exception_hits=exception_hits,
            unrelated_hit=unrelated_hit,
        ),
        elapsed_ms=elapsed_ms,
        usage=usage,
        run_dir=str(lab),
    )
    native.save(lab / "summary.json", report)
    print(report["status"], lab / "summary.json", flush=True)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preflight-live", action="store_true",
                        help="Run 1 live extraction call on the frozen A trace and check offline recall")
    args = parser.parse_args()
    if args.preflight_live:
        preflight_extract(runtime.provider(), "live")
    else:
        offline_admission()
