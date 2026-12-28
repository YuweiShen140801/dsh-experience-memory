"""E1-02 候选经验审核

Blind, session-level review of pilot04. Only 'run' sends requests."""
import argparse
import fcntl
import json
import subprocess
import time
from collections import Counter

from experiments.extraction import batch_v4 as batch
from experiments.extraction import pilot
from experiments.common import trace_io
from experiments.extraction.pilot import check, dump
from experiments.extraction.batch_v4 import read, digest

NAME = "pilot04-review-v1"
LABELS = ("retain", "revise", "fold", "reject")


def jobs():
    # Build inputs exclusively from frozen traces and validated extraction output.
    plan = read(pilot.BASE / "datasets" / batch.GROUP / "cases.json")
    extraction, samples = batch.load_batch(plan)
    runs = batch.previous(samples)
    rubric = (pilot.BASE / "extraction" / "prompt.review.v1.zh.txt").read_text(encoding="utf-8")
    tasks = {}
    for n, (sid, raw) in enumerate(samples.items(), 1):
        folder, meta = runs[sid]
        sample = json.loads(raw)
        check(meta["status"] == "checked" and meta["input_sha256"] ==
              digest(pilot.task_text(extraction, sample).encode()), "Extraction changed")
        data = pilot.validate_response(read(folder / "response.json"), sample["events"], version="v4")
        check(data == read(folder / "candidates.json"), "Candidate mismatch")
        candidates = [dict(candidate=i, record=c["record"], evidence_ids=c["evidence_ids"])
                      for i, c in enumerate(data["candidates"], 1)]
        if candidates:
            task = rubric + "\n候选 JSON\n" + json.dumps(candidates, ensure_ascii=False)
            task = pilot.task_text(task, sample)
            tasks[n] = dict(task=task, run=folder.name, candidates=candidates, events=sample["events"])
    check(len(tasks) == 8 and sum(len(t["candidates"]) for t in tasks.values()) == 14, "Unexpected batch")
    return tasks


def validate_item(row, i, count, lookup):
    check(isinstance(row, dict) and set(row) == {"candidate", "decision", "reason",
          "result_ids", "merge_into"}, "Bad review fields")
    check(type(row["candidate"]) is int and row["candidate"] == i, "Wrong candidate")
    check(row["decision"] in LABELS and isinstance(row["reason"], str)
          and row["reason"].strip(), "Invalid decision or reason")
    trace_io.resolve_evidence(row["result_ids"], lookup)
    target = row["merge_into"]
    if row["decision"] == "fold":
        check(type(target) is int and 1 <= target <= count and target != i, "Invalid merge")
    else:
        check(target is None, "Unexpected merge")


def validate(response, job):
    data = json.loads(pilot.response_text(response))
    check(isinstance(data, dict) and set(data) == {"reviews"}, "Expected reviews")
    rows = data["reviews"]
    check(isinstance(rows, list) and len(rows) == len(job["candidates"]), "Wrong review count")
    lookup = {e["id"]: e for e in job["events"]}
    for i, row in enumerate(rows, 1):
        validate_item(row, i, len(rows), lookup)
    for row in rows:
        if row["decision"] == "fold":
            check(rows[row["merge_into"]-1]["decision"] in ("retain", "revise"), "Bad merge target")
    return rows


def submit(folder, job, env, validator=validate, *, stop_on_invalid=False):
    work = folder / "workspace"
    work.mkdir(parents=True)
    start = time.monotonic()
    meta = dict(source_run=job["run"], model=batch.MODEL, input_sha256=digest(job["task"].encode()),
                status="interrupted")
    try:
        proc = subprocess.run(pilot.headless_command(), input=job["task"], cwd=work, env=env,
                              capture_output=True, encoding="utf-8", timeout=180)
        meta["returncode"] = proc.returncode
        check(proc.returncode == 0, "DSH exited " + str(proc.returncode))
        response = pilot.parse_stream(proc.stdout)
        dump(folder / "response.json", response)
        check(not response["tools"], "Unexpected tool use")
        try:
            rows = validator(response, job)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            meta.update(status="invalid", error=pilot.failure_reason(exc))
            if stop_on_invalid:
                raise SystemExit("输出校验失败，已停止。请保留结果，无需重试。") from exc
            print("输出校验失败，保留原始响应，继续下一组。")
            return
        dump(folder / "reviews.json", rows)
        count = sum(row.get("valid", True) for row in rows)
        meta.update(status="checked" if count == len(rows) else "partial", count=count)
    except (ValueError, OSError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        meta.update(status="failed", error=pilot.failure_reason(exc))
        raise SystemExit("DSH 调用异常，已停止。请保留结果，无需重试。") from exc
    finally:
        meta["elapsed_ms"] = round((time.monotonic()-start)*1000)
        dump(folder / "meta.json", meta)


def compare(root, tasks):
    # Reference labels are read locally only after running the reviewers.
    reference = read(pilot.BASE / "reports/extraction/pilot04-review.json")
    labels = {(x["case"], x["candidate"]): x for x in reference["decisions"]}
    origins = {x["case"]: x["run"] for x in reference["sessions"]}
    rows = []
    for n, job in tasks.items():
        folder = root / f"{n:02}"
        if not (folder / "reviews.json").exists():
            continue
        reviews = validate(read(folder / "response.json"), job)
        check(origins[n] == job["run"] and reviews == read(folder / "reviews.json"), "Review mismatch")
        for c, row in zip(job["candidates"], reviews):
            ref = labels[n, row["candidate"]]
            check(ref["title"] == c["record"]["title"] and ref["evidence_ids"] == c["evidence_ids"],
                  "Reference mismatch")
            rows.append(dict(case=n, candidate=row["candidate"], reference=ref["decision"],
                             predicted=row["decision"]))
    matches = sum(x["reference"] == x["predicted"] for x in rows)
    print(f"有效审核 {len(rows)}/14，与上次助手评审一致 {matches}/{len(rows)}。" if rows
          else "暂无有效审核。")
    return dict(rows=rows, matched=matches, counts=dict(Counter(x["predicted"] for x in rows)))


def main(run=False):
    execute(run, NAME, "prompt.review.v1.zh.txt", jobs, validate, compare)


def execute(run, name, rubric, prepare_jobs, validator, summarize):
    root = pilot.BASE / "runs" / name
    with (pilot.BASE / "extraction" / rubric).open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        tasks = prepare_jobs()
        env = pilot.headless_env()
        check(env["DEEPSEEK_MODEL"] == batch.MODEL, "Model changed")
        manifest = {str(n): digest(job["task"].encode()) for n, job in tasks.items()}
        if root.exists():
            check(read(root / "manifest.json") == manifest, "Review input changed")
        pending = [n for n in tasks if not (root / f"{n:02}").exists()]
        print(f"审核 14 条候选，共 8 组，待提交 {len(pending)} 组。")
        if not run:
            if root.exists():
                summarize(root, tasks)
            return
        if not root.exists():
            root.mkdir()
            dump(root / "manifest.json", manifest)
        print("审核结果目录", root)
        for n in pending:
            print(f"审核原会话 {n:02}，候选 {len(tasks[n]['candidates'])} 条。", flush=True)
            submit(root / f"{n:02}", tasks[n], env, validator)
        summary = summarize(root, tasks)
        if not (root / "comparison.json").exists():
            dump(root / "comparison.json", summary)
        if len(summary["rows"]) != 14:
            raise SystemExit("存在未通过的审核，请保留结果，无需重试。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["check", "run"])
    main(parser.parse_args().action == "run")
