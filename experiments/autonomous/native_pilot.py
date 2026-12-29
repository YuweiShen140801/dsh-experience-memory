"""Native PEM experiment. Python stages fixtures and audits DSH, never supplies advice."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import subprocess
import time

try:
    from compression import zstd
except ImportError:
    import zstandard as zstd

from . import runtime
from .pilot import cases

PLUGIN = runtime.BASE.parents[1] / "plugin"
A_QUERY = ("核算北仓的有效库存总件数。只查当前目录中的文件。请按本地规则核算，"
           "说明操作顺序和原因，列出计入的批次并独立复核，说明复核结果。最后一行只写总件数。")


def save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def stage(lab):
    # Headless suppresses plugin info logs. Redirect diagnostics only in a private copy.
    bundle = lab / "bundle"
    shutil.copytree(PLUGIN, bundle, ignore=shutil.ignore_patterns("node_modules", "test", "integration", ".git"))
    for name in ("learn.js", "index.js"):
        file = bundle / "autonomous" / name
        file.write_text(re.sub(r"ctx\.logger\.(info|warn)\(", "console.error(", file.read_text()))
    return bundle


def items(home):
    path = home / "storages/pem.json"
    return json.loads(path.read_text())["tables"]["items"] if path.exists() else {}


def audit(home, sid):
    path, = (home / "sessions").rglob("session.v4.jsonl.zstd")
    if path.parent.name != sid:
        raise ValueError("Unexpected session")
    supplied = []
    with zstd.open(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            if row["type"] == "user/message":
                source = row["data"].get("source", {})
                if source.get("kind") == "pem-recall":
                    supplied.append(source["itemId"])
    return supplied


def run_case(lab, name, query, files, expected, provider, *, arm=None, bundle=None):
    off = (name == "B_OFF") if arm is None else (arm == "OFF")
    bundle = bundle or lab / "bundle"
    work, folder = lab / "work", lab / name
    home = folder / "home"
    home.mkdir(parents=True)
    work.mkdir()
    for filename, text in files.items():
        (work / filename).write_text(text)
    env = dict(runtime.environment(home, provider), PEM_TEST_WORK=str(work))
    def dsh(*args, task=None):
        result = subprocess.run([runtime.DSH_BIN, *args], cwd=work, env=env, input=task,
                                text=True, capture_output=True, timeout=240 if task else 60)
        log = result.stderr.replace(provider["DEEPSEEK_API_KEY"], "[redacted]")
        (folder / (args[0] + ".log")).write_text(log)
        if task:
            (folder / "events.jsonl").write_text(result.stdout.replace(provider["DEEPSEEK_API_KEY"], "[redacted]"))
        if result.returncode:
            raise RuntimeError(f"DSH failed: {name}/{args[0]}.log")
        return result.stdout, log

    dsh("plugin", "--profile", "headless", "add", "--offline", "--store-dir",
        str(home / ".pnpm-store"), "file:" + str(bundle))
    if name != "A":
        storage = home / "storages"
        storage.mkdir(exist_ok=True)
        shutil.copyfile(lab / "A/home/storages/workspace.json", storage / "workspace.json")
        if not off:
            shutil.copyfile(lab / "frozen.json", storage / "pem.json")
    before = items(home)
    if (name == "A" or off) and before:
        raise ValueError("Expected empty memory")
    patch = folder / "task.yml"
    lines = (runtime.CONFIG / "tools.patch.yml").read_text().splitlines()
    lines = [s for s in lines if not s.startswith(("- {id: tool-fs,", "- {id: tool-fs-search,"))]
    fixture = runtime.BASE / "tests/workspace.mjs"
    lines.extend(["- insert:", "    - id: workspace", "      name: '@deepseek-ai/dsh-workspace'",
                  "    - id: pem-test-workspace", f"      name: '{fixture}'",
                  "- id: pem", "  config:", f"    autoExtract: {json.dumps(name == 'A')}",
                  f"    autoRecall: {json.dumps(not off)}", "    allowUnreviewed: true"])
    patch.write_text("\n".join(lines) + "\n")
    start = time.monotonic()
    raw, log = dsh("headless", "--patch", str(runtime.CONFIG / "provider.patch.yml"), "--patch",
                   str(patch), "--json", "--permission-mode", "read-only", "--approval-policy",
                   "never", "-", task=query)
    elapsed = round((time.monotonic() - start) * 1000)
    rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    final, = [r for r in rows if r["type"] == "final"]
    if final["reason"]["kind"] != "completed":
        raise RuntimeError("Incomplete task")
    supplied = audit(home, final["sessionId"])
    calls = [r for r in rows if r["type"] == "tool_call"]
    usage = [(r.get("usage") or {}).get("totalTokens") for r in rows if r.get("phase") == "step_end"]
    tokens = sum(usage) if usage and None not in usage else None
    signals = re.findall(r"pem: (?:trigger|skip)=(\w+)", log)
    extraction = re.findall(r"pem: extraction elapsedMs=(\d+) tokens=(\d+|unknown)", log)
    after = items(home)
    errors = re.findall(r"pem: skipped (\w+)", log)
    if name != "A" and (before != after or signals or extraction):
        errors.append("unexpected_learning")
    if any(i not in before for i in supplied) or len(supplied) > 1:
        errors.append("unexpected_recall")
    if any(c["tool"].startswith("experience_") for c in calls):
        errors.append("manual_memory_tool")
    answer = final["text"].strip()
    if name == "A":
        answer = answer.splitlines()[-1] if answer else ""
    result = dict(correct=answer == expected, supplied=supplied, signals=signals, errors=errors,
                  tool_calls=len(calls), steps=len(usage), task_tokens=tokens, elapsed_ms=elapsed,
                  extraction_completed=len(extraction), extraction_usage=extraction,
                  read_attempts=[Path(c["input"]["file_path"]).name for c in calls
                                 if c["tool"] == "read" and c["input"].get("file_path")])
    if name == "A":
        eligible = [k for k, v in after.items() if v.get("createdBy") == "automatic"
                    and v.get("sourceSession") == final["sessionId"] and v.get("state") == "candidate"
                    and (
                        (v.get("policy") == "v0.7" and v.get("trustLevel") == "active")
                        or (v.get("policy") == "layered-v1" and v.get("level") in ("trial", "warning", "preference"))
                        or (v.get("triggerReason") in ("verified_method", "recovery") and v.get("evidenceCalls"))
                    )]
        result.update(candidates=len(after), eligible=eligible)
        if len(eligible) == len(after) == 1:
            shutil.copyfile(home / "storages/pem.json", lab / "frozen.json")
    work.rename(folder / "input")
    return result


def execute(provider, mode):
    runtime.verify_runtime()
    lab = runtime.BASE / "runs" / datetime.now(timezone.utc).strftime(f"native-{mode}-%Y%m%dT%H%M%S%fZ")
    lab.mkdir(parents=True, mode=0o700)
    print("结果目录", lab, flush=True)
    bundle = stage(lab)
    report = dict(mode=mode, version=json.loads((bundle / "package.json").read_text())["version"],
                  model=provider["DEEPSEEK_MODEL"], cases={}, adoption="unverified")
    results = report["cases"]
    for name, (query, files, expected) in cases():
        print("运行", name, flush=True)
        try:
            result = run_case(lab, name, A_QUERY if name == "A" else query, files, expected, provider)
            results[name] = result
            print(name, "答对", result["correct"], "触发或跳过", result["signals"],
                  "附加经验", bool(result["supplied"]), "主任务 Token", result["task_tokens"], flush=True)
            if result["errors"] or (name == "A" and not (lab / "frozen.json").exists()):
                report["status"] = "stopped:" + name
                break
        except BaseException as exc:
            report["status"] = f"failed:{name}:{type(exc).__name__}"
            raise
        finally:
            save(lab / "summary.json", report)
    else:
        off, on = results["B_OFF"], results["B_ON"]
        report.update(status="completed", comparison=dict(
            correct_delta=int(on["correct"]) - int(off["correct"]),
            tool_call_delta=on["tool_calls"] - off["tool_calls"],
            b_supplied=bool(on["supplied"]), c_supplied=bool(results["C"]["supplied"])))
    save(lab / "summary.json", report)
    print(report["status"], lab / "summary.json")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.parse_args()
    execute(runtime.provider(), "live")
