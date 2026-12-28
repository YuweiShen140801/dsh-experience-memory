"""E1-02 候选经验审核

Compact review of frozen candidates. Reference labels stay local."""
import argparse
import json
from collections import Counter
from experiments.extraction import review_v1 as v
from experiments.extraction.review_replay import inspect_items

NAME = "pilot04-review-v2"
PROMPT = "prompt.review.v2.zh.txt"


def compact(job, rubric):
    lookup = {e["id"]: e for e in job["events"]}
    cited = {eid for c in job["candidates"] for eid in c["evidence_ids"]}
    users, tools = [], []
    for e in job["events"]:
        if e["role"] == "user":
            users.append(e["text"])
        if e["role"] != "result" or not e["text"].strip():
            continue
        call = lookup[e["call"]]
        text = e["text"]
        shorten = e["id"] not in cited and len(text) > 480
        if shorten:
            text = text[:320] + "\n[…截断…]\n" + text[-140:]
        tools.append([e["id"], e["tool"], call["text"], e["status"], text,
                      bool(shorten or e.get("truncated") or call.get("truncated"))])
    v.check(cited <= {row[0] for row in tools}, "Missing cited evidence")
    payload = dict(candidates=job["candidates"], user_context=users, tools=tools)
    return rubric + "\n" + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def jobs():
    tasks = v.jobs()
    rubric = (v.pilot.BASE / "extraction" / PROMPT).read_text(encoding="utf-8")
    before = sum(len(j["task"]) for j in tasks.values())
    for job in tasks.values():
        job["task"] = compact(job, rubric)
    after = sum(len(j["task"]) for j in tasks.values())
    print(f"输入字符 {before} → {after}，减少 {1-after/before:.1%}。")
    return tasks


def validate(response, job):
    rows = inspect_items(response, job)
    data = json.loads(v.pilot.response_text(response))["reviews"]
    for row in rows:
        if row["valid"]:
            source = next(x for x in data if isinstance(x, dict) and type(x.get("candidate")) is int
                          and x["candidate"] == row["candidate"])
            row.update(source)
    return rows


def references(tasks):
    base = v.pilot.BASE / "reports/extraction"
    original = v.read(base / "pilot04-review.json")
    refs = {(x["case"], x["candidate"]): (x["decision"], "assistant_initial")
            for x in original["decisions"]}
    for x in v.read(base / "pilot04-disagreements.json")["rows"]:
        job = tasks[x["case"]]
        c = job["candidates"][x["candidate"]-1]
        v.check(x["source_run"] == job["run"] and x["title"] == c["record"]["title"]
                and x["evidence_ids"] == c["evidence_ids"], "Reference changed")
        refs[x["case"], x["candidate"]] = (x["decision"], x["reviewer"])
    return refs


def score(root, tasks, refs, current):
    rows, invalid = [], []
    usage = Counter()
    ms = 0
    for n, job in tasks.items():
        folder = root / f"{n:02}"
        if (folder / "meta.json").exists():
            meta = v.read(folder / "meta.json")
            v.check(meta["source_run"] == job["run"] and
                    meta["input_sha256"] == v.digest(job["task"].encode()), "Run mismatch")
            ms += meta["elapsed_ms"]
        if not (folder / "response.json").exists():
            continue
        response = v.read(folder / "response.json")
        for entry in response["usage"]:
            if isinstance(entry, dict) and isinstance(entry.get("totalTokens"), int):
                usage.update(total=entry["totalTokens"], steps=1)
        if current and not (folder / "reviews.json").exists():
            continue
        reviews = validate(response, job)
        if current:
            v.check(reviews == v.read(folder / "reviews.json"), "Review mismatch")
        for row in reviews:
            key = n, row["candidate"]
            if not row["valid"]:
                invalid.append(dict(case=n, **row))
                continue
            ref, reviewer = refs[key]
            rows.append(dict(case=n, candidate=key[1], predicted=row["decision"], reference=ref,
                             reviewer=reviewer, match=row["decision"] == ref))
    return dict(rows=rows, invalid=invalid, matched=sum(x["match"] for x in rows),
                elapsed_ms=ms, total_tokens=usage["total"], usage_steps=usage["steps"])


def compare(root, tasks):
    refs = references(tasks)
    old = score(root.parent / v.NAME, v.jobs(), refs, False)
    new = score(root, tasks, refs, True)
    for version, result in [("v1 逐条回放", old), ("v2", new)]:
        count = len(result["rows"])
        print(f"{version} 有效审核 {count}/14，一致 {result['matched']}/{count}，"
              f"已记录 {result['total_tokens']} Token。")
    new["v1_replay"] = old
    return new


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["check", "run"])
    v.execute(parser.parse_args().action == "run", NAME, PROMPT, jobs, validate, compare)
