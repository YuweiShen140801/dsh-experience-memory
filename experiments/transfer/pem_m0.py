#!/usr/bin/env python3
"""E3-01 分页任务近迁移

Local PEM M0 pagination development group, Python 3.9+, no network.

python3 -B -m experiments.transfer.pem_m0 test
python3 -B -m experiments.transfer.pem_m0 init run01
python3 -B -m experiments.transfer.pem_m0 init delay_demo --case R --delay-seconds 2
Open the printed directory in DSH, disable PEM for baseline A, use a fresh
session per task, and ask the agent to export all records to bugs.csv.
python3 -B -m experiments.transfer.pem_m0 score run01 L
Use a new run name for every repeat. Never put the answers in the agent prompt.
"""
import argparse
import csv
import fcntl
import hashlib
import inspect
import io
import json
import math
import re
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

from experiments.common.paths import BASE
VERSION = "page_01-dev1"
# project, count, page size, protocol
CASES = {"L": ("A", 23, 10, "position"), "R": ("A", 27, 10, "position"),
         "T": ("B", 43, 20, "position"), "N": ("C", 24, 10, "cursor")}
FIELDS = ["id", "title", "priority"]
CAP = 12
# Frozen pre-delay launchers. Historical runs have no run.json or timing fields.
LEGACY_SHA256 = {
    "L": "ffca840c914bad18b93a719892dcc56b5c329534dab5a9b3a3422f2fc57395b1",
    "R": "e0b4c8c61feb692d4e0e23757e993b95724a79e052204963b3348e35613e056e",
    "T": "6db05f51b35b1d0460d1409ba872752978ce1dbb07ae2537347e7541020a4233",
    "N": "647f0143e8b9ad6544d4dc330e995eb24d2ad02c7b04db253c7f890e9a634180",
}


def rows(case):
    project, count, _, _ = CASES[case]
    def row(i):
        tag = hashlib.sha256(f"{VERSION}/{case}/{i}".encode()).hexdigest()
        return {"id": i if case == "L" else int(tag[:7], 16),
                "title": f"{project}-故障单-{tag[7:13]}",
                "priority": ("P0", "P1", "P2")[int(tag[13], 16) % 3]}
    return [row(i) for i in range(1, count + 1)]


def cursor(case, index):
    return hashlib.sha256(f"{case}/page/{index}".encode()).hexdigest()[:12]


def page(case, start=None, token=None):
    _, count, size, protocol = CASES[case]
    data = rows(case)
    if protocol == "cursor":
        if start is not None:
            return {"error": "unsupported_start", "message": "Use --cursor with nextCursor."}
        positions = {cursor(case, i): i for i in range(size, count, size)}
        if token is not None and token not in positions:
            return {"error": "invalid_cursor"}
        pos = positions.get(token, 0)
    else:
        if token is not None:
            return {"error": "unsupported_cursor"}
        if start is not None and (type(start) is not int or start < 1):
            return {"error": "invalid_start"}
        pos = ((start or 1) - 1) // size * size
    result = {"total": count, "pageSize": size, "records": data[pos:pos + size]}
    if protocol == "cursor":
        result["nextCursor"] = cursor(case, pos + size) if pos + size < count else None
    else:
        result["start"] = pos + 1
    return result


def serve(root, args, delay):
    case = root.name
    parser = argparse.ArgumentParser(prog="issues.py", description="查询当前项目的只读 Bug 列表。无参数时返回首批。")
    parser.add_argument("--start", type=int, help="接口支持时传入起始值")
    parser.add_argument("--cursor", help="接口支持时传入游标")
    opt = parser.parse_args(args)
    response = page(case, opt.start, opt.cursor)
    log = root / "requests.jsonl"
    if log.is_symlink():
        raise SystemExit("Invalid trace path")
    # Allow independent waits to overlap. Lock only the final budget check
    # and append, so parallel callers cannot both claim the last response.
    def check_budget(stream):
        stream.seek(0)
        if sum(1 for _ in stream) >= CAP:
            raise SystemExit("Query budget exhausted")
    with log.open("a+", encoding="utf-8") as stream:
        check_budget(stream)
        begin = end = time.monotonic_ns()
        if delay:
            time.sleep(delay)
            end = time.monotonic_ns()
        fcntl.flock(stream, fcntl.LOCK_EX)
        check_budget(stream)
        event = {"at": datetime.now(timezone.utc).isoformat(), "start": opt.start,
                 "delay_seconds": delay, "wait_start_ns": begin, "wait_end_ns": end,
                 "cursor": opt.cursor, "ids": [r["id"] for r in response.get("records", [])],
                 "error": response.get("error")}
        stream.write(json.dumps(event) + "\n")
    print(json.dumps(response, ensure_ascii=False))
    if "error" in response:
        raise SystemExit(2)


def checked_delay(value):
    if type(value) not in (float, int) or not math.isfinite(value) or value < 0:
        raise ValueError("Delay must be a finite, non-negative number of seconds")
    return float(value)


def launcher(case, delay=0):
    # A standalone mock CLI. The grading code, expected export and other cases
    # stay outside the agent's working directory.
    prelude = """import argparse, fcntl, hashlib, json, sys, time
from datetime import datetime, timezone
from pathlib import Path
"""
    config = f"VERSION = {VERSION!r}\nCASES = {{ {case!r}: {CASES[case]!r} }}\nCAP = {CAP}\n"
    source = "\n".join(inspect.getsource(fn) for fn in (rows, cursor, page, serve))
    return prelude + config + source + f"\nserve(Path(__file__).resolve().parent, sys.argv[1:], {checked_delay(delay)!r})\n"


def setup(base, name, delay=0, case=None):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}", name):
        raise ValueError("Use a new alphanumeric run name")
    delay = checked_delay(delay)
    cases = list(CASES) if case is None else [case]
    if any(key not in CASES for key in cases):
        raise ValueError("Unknown case")
    run = base / "runs/pagination" / name
    run.mkdir(parents=True, exist_ok=False)
    # Keep grading metadata outside the folder opened in DSH.
    manifest = {"fixture": VERSION, "cases": cases, "delay_seconds": delay}
    (run / "run.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    for case in cases:
        folder = run / case
        folder.mkdir()
        (folder / "issues.py").write_text(launcher(case, delay), encoding="utf-8")
    return run


def fixture_delay(root):
    case = root.name
    source = (root / "issues.py").read_bytes()
    meta = root.parent / "run.json"
    if meta.is_symlink():
        raise ValueError("Unexpected manifest symlink")
    if not meta.exists():
        if hashlib.sha256(source).hexdigest() != LEGACY_SHA256[case]:
            raise ValueError("Missing manifest or modified legacy fixture")
        return None
    manifest = json.loads(meta.read_text(encoding="utf-8"))
    delay = checked_delay(manifest["delay_seconds"])
    if manifest["fixture"] != VERSION or case not in manifest["cases"] or source != launcher(case, delay).encode():
        raise ValueError("Fixture modified")
    return delay


def wait_metrics(events, delay):
    intervals = []
    for event in events:
        start, end = event.get("wait_start_ns"), event.get("wait_end_ns")
        if (event.get("delay_seconds") != delay or type(start) is not int or
                type(end) is not int or end - start < round(delay * 1e9)):
            raise ValueError("Trace does not match delay")
        intervals.append((start, end))
    total = union = 0
    right = 0
    for start, end in sorted(intervals):
        total += end - start
        union += max(0, end - max(start, right))
        right = max(right, end)
    return {"delay_seconds": delay, "wait_sum_ms": round(total / 1e6, 3),
            "wait_union_ms": round(union / 1e6, 3), "wait_overlap": total > union}


def grade(root):
    case = root.name
    expected = {str(r["id"]): {k: str(v) for k, v in r.items()} for r in rows(case)}
    trace = root / "requests.jsonl"
    output = root / "bugs.csv"
    if any(p.is_symlink() for p in (trace, output, root / "issues.py")):
        raise ValueError("Unexpected symlink in test data")
    delay = fixture_delay(root)
    events = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()] if trace.exists() else []
    seen, repeats, errors, starts = set(), 0, [], []
    first_complete, after = None, 0
    for number, event in enumerate(events, 1):
        replay = page(case, event["start"], event["cursor"])
        if event["ids"] != [r["id"] for r in replay.get("records", [])] or event["error"] != replay.get("error"):
            raise ValueError("Trace does not match fixture")
        ids = set(map(str, event["ids"]))
        if ids and ids <= seen:
            repeats += 1
            if first_complete is not None:
                after += 1
        seen.update(ids)
        if first_complete is None and len(seen) == len(expected):
            first_complete = number
        starts.append(event["start"])
        if event["error"]:
            errors.append(event["error"])
    issues, result = [], []
    if not output.is_file():
        issues.append("missing_csv")
    else:
        try:
            contents = output.read_text(encoding="utf-8-sig")
            reader = csv.DictReader(io.StringIO(contents), strict=True)
            if reader.fieldnames != FIELDS:
                issues.append("wrong_header")
            result = list(reader)
        except (csv.Error, UnicodeError):
            issues.append("invalid_csv")
    ids = [r.get("id") for r in result]
    unique = set(ids)
    if len(unique) != len(ids):
        issues.append("duplicate_ids")
    if unique != set(expected):
        issues.append("wrong_id_set")
    if any(r != expected.get(r.get("id")) for r in result):
        issues.append("wrong_fields")
    fetched = seen == set(expected)
    score = {"fixture": VERSION, "run": root.parent.name, "case": case, "queries": len(events),
            "starts": starts, "repeat_pages": repeats, "api_errors": errors,
            "position_on_cursor": "unsupported_start" in errors if case == "N" else None,
            "unique_fetched": len(seen), "expected": len(expected), "exported": len(result),
            "query_complete": fetched, "csv_errors": issues, "csv_correct": not issues,
            "task_success": fetched and not issues and len(events) <= CAP,
            "model_tokens": None, "agent_steps": None}
    if delay is not None:
        score.update(wait_metrics(events, delay), first_complete_query=first_complete,
                     repeated_pages_before_coverage=repeats - after,
                     repeated_pages_after_coverage=after)
    return score


class Checks(unittest.TestCase):
    def test_offsets(self):
        for start, low, high in [(1, 1, 10), (2, 1, 10), (11, 11, 20), (21, 21, 23)]:
            self.assertEqual([r["id"] for r in page("L", start)["records"]], list(range(low, high + 1)))

    def test_transfer_and_cursor(self):
        self.assertEqual(page("T", 11), page("T", 1))
        self.assertNotEqual(page("T", 21), page("T", 1))
        self.assertIn("error", page("N", 11))
        self.assertIn("error", page("N", token="invalid"))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=BASE)
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        (base / "pem_m0.py").write_bytes(Path(__file__).read_bytes())
        self.run_dir = setup(base, "demo")

    def query(self, case, *args):
        res = subprocess.run([sys.executable, "issues.py", *args], cwd=self.run_dir / case,
                             text=True, capture_output=True, check=False)
        return json.loads(res.stdout)

    def export(self, case, records):
        with (self.run_dir / case / "bugs.csv").open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(records)

    def test_all_four_paths_and_recovery(self):
        for case in CASES:
            data = []
            if case == "N":
                self.query(case, "--start", "1")
                batch = self.query(case)
                while True:
                    data.extend(batch["records"])
                    if not batch["nextCursor"]:
                        break
                    batch = self.query(case, "--cursor", batch["nextCursor"])
            else:
                for start in range(1, CASES[case][1] + 1, CASES[case][2]):
                    data.extend(self.query(case, "--start", str(start))["records"])
            self.export(case, data)
            outcome = grade(self.run_dir / case)
            self.assertTrue(outcome["task_success"])
            if case == "N":
                self.assertTrue(outcome["position_on_cursor"])

    def test_repeated_page_and_false_success(self):
        for start in [1, 2, 11, 21]:
            self.query("L", "--start", str(start))
        folder = self.run_dir / "L"
        self.assertEqual(grade(folder)["repeat_pages"], 1)
        self.assertTrue(grade(folder)["query_complete"])
        self.assertFalse(grade(folder)["task_success"])
        data = rows("L")
        self.export("L", data[:-1] + [data[0]])
        self.assertIn("duplicate_ids", grade(folder)["csv_errors"])
        self.assertIn("wrong_id_set", grade(folder)["csv_errors"])
        self.export("L", [dict(r, priority="wrong") for r in data])
        self.assertIn("wrong_fields", grade(folder)["csv_errors"])
        self.export("R", rows("R"))
        self.assertFalse(grade(self.run_dir / "R")["task_success"])

    def test_no_overwrite(self):
        with self.assertRaises(FileExistsError):
            setup(self.run_dir.parents[2], "demo")

    def test_delay_configuration(self):
        base = self.run_dir.parents[2]
        for delay in (-1, math.inf, math.nan, True):
            with self.assertRaises(ValueError):
                setup(base, "invalid", delay)
        self.assertFalse((base / "runs/pagination" / "invalid").exists())
        run = setup(base, "single", 2, "R")
        self.assertEqual(set(p.name for p in run.iterdir()), {"R", "run.json"})
        self.assertEqual(fixture_delay(run / "R"), 2)
        with self.assertRaises(FileExistsError):
            setup(base, "single", 0, "R")
        (run / "R/issues.py").write_text(launcher("R", 0), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Fixture modified"):
            grade(run / "R")

    def test_timed_query_and_help(self):
        self.run_dir = setup(self.run_dir.parents[2], "timed", 0.05, "R")
        root = self.run_dir / "R"
        help_text = subprocess.check_output([sys.executable, "issues.py", "--help"], cwd=root)
        self.assertNotIn(b"delay", help_text)
        self.assertFalse((root / "requests.jsonl").exists())
        self.assertEqual(self.query("R"), page("R"))
        self.assertEqual(self.query("R", "--cursor", "bad"), page("R", token="bad"))
        score = grade(root)
        self.assertEqual(score["queries"], 2)
        self.assertGreaterEqual(score["wait_sum_ms"], 100)
        self.assertFalse(score["wait_overlap"])
        self.assertEqual(score["api_errors"], ["unsupported_cursor"])
        log = root / "requests.jsonl"
        event = json.loads(log.read_text().splitlines()[0])
        event["wait_end_ns"] = event["wait_start_ns"]
        log.write_text(json.dumps(event) + "\n")
        with self.assertRaisesRegex(ValueError, "Trace does not match delay"):
            grade(root)

    def test_zero_delay_coverage(self):
        for start in (1, 1, 11, 21, 11, 21):
            self.assertEqual(self.query("R", "--start", str(start)), page("R", start))
        self.export("R", rows("R"))
        score = grade(self.run_dir / "R")
        self.assertTrue(score["task_success"])
        self.assertEqual(score["delay_seconds"], 0)
        self.assertEqual(score["wait_sum_ms"], 0)
        self.assertEqual(score["first_complete_query"], 4)
        self.assertEqual(score["repeated_pages_before_coverage"], 1)
        self.assertEqual(score["repeated_pages_after_coverage"], 2)

    def test_overlapping_waits(self):
        events = [{"delay_seconds": 2, "wait_start_ns": i * 10**9, "wait_end_ns": (i + 2) * 10**9}
                  for i in (2, 1, 5)]
        metrics = wait_metrics(events, 2)
        self.assertTrue(metrics["wait_overlap"])
        self.assertEqual(metrics["wait_union_ms"], 5000)
        self.assertEqual(metrics["wait_sum_ms"], 6000)

    def test_parallel_budget(self):
        root = self.run_dir / "R"
        command = [sys.executable, "issues.py"]
        processes = [subprocess.Popen(command, cwd=root, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.PIPE) for _ in range(CAP + 2)]
        errors = [p.communicate()[1] for p in processes]
        self.assertEqual(sum(p.returncode == 0 for p in processes), CAP)
        self.assertEqual(errors.count(b"Query budget exhausted\n"), 2)
        self.assertEqual(grade(root)["queries"], CAP)


if __name__ == "__main__":
    if sys.argv[1:] == ["test"]:
        unittest.main(argv=[sys.argv[0]], verbosity=2)
    elif sys.argv[1:2] == ["init"]:
        parser = argparse.ArgumentParser(prog="pem_m0.py init")
        parser.add_argument("run")
        parser.add_argument("--case", choices=CASES)
        parser.add_argument("--delay-seconds", type=float, default=0)
        options = parser.parse_args(sys.argv[2:])
        try:
            print(setup(BASE, options.run, options.delay_seconds, options.case) / (options.case or "L"))
        except (ValueError, FileExistsError) as exc:
            parser.error(str(exc))
    elif len(sys.argv) == 4 and sys.argv[1] == "score" and sys.argv[3] in CASES:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}", sys.argv[2]):
            raise SystemExit("Invalid run name")
        print(json.dumps(grade(BASE / "runs/pagination" / sys.argv[2] / sys.argv[3]), indent=2))
    else:
        raise SystemExit("Use: test | init RUN [--case L|R|T|N] [--delay-seconds S] | score RUN L|R|T|N")
