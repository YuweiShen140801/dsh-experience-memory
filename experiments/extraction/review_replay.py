"""E1-02 候选经验审核

Offline candidate-level validation of saved reviews. No model calls or edits to runs."""
import json
from experiments.extraction import review_v1 as v


def inspect_items(response, job):
    data = json.loads(v.pilot.response_text(response))
    v.check(isinstance(data, dict) and set(data) == {"reviews"} and isinstance(data["reviews"], list),
            "Bad review envelope")
    lookup = {e["id"]: e for e in job["events"]}
    count = len(job["candidates"])
    grouped = {i: [] for i in range(1, count + 1)}
    for row in data["reviews"]:
        number = row.get("candidate") if isinstance(row, dict) else None
        if type(number) is int and number in grouped:
            grouped[number].append(row)
    items = {}
    for i, rows in grouped.items():
        try:
            v.check(len(rows) == 1, "Duplicate or missing candidate")
            row = rows[0]
            v.validate_item(row, i, count, lookup)
            items[i] = dict(candidate=i, valid=True, decision=row["decision"])
        except ValueError as exc:
            items[i] = dict(candidate=i, valid=False, error=str(exc))
    for i, item in items.items():
        if item.get("decision") == "fold":
            target = grouped[i][0]["merge_into"]
            if items[target].get("decision") not in ("retain", "revise"):
                items[i] = dict(candidate=i, valid=False, error="Invalid merge target")
    return list(items.values())


def replay():
    base = v.pilot.BASE
    root = base / "runs" / v.NAME
    labels = {(r["case"], r["candidate"]): r["decision"]
              for r in v.read(base / "reports/extraction/pilot04-review.json")["decisions"]}
    rows = []
    for n, job in v.jobs().items():
        folder = root / f"{n:02}"
        meta = v.read(folder / "meta.json")
        v.check(meta["input_sha256"] == v.digest(job["task"].encode()) and
                meta["source_run"] == job["run"], "Input changed")
        for item in inspect_items(v.read(folder / "response.json"), job):
            rows.append(dict(case=n, reference=labels[n, item["candidate"]], **item))
    valid = [r for r in rows if r["valid"]]
    return dict(total=len(rows), valid=len(valid),
                matched=sum(r["decision"] == r["reference"] for r in valid), rows=rows)


if __name__ == "__main__":
    report = replay()
    print({k: v for k, v in report.items() if k != "rows"})
    print([r for r in report["rows"] if not r["valid"]])
