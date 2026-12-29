"""Four independent read-only tasks. Only the first is allowed to learn."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil

from . import loop, runtime

RULE = """库存核算规则
按批次号分组，先取每组修订号最大的行，再剔除状态为撤销的批次。
不能先过滤撤销行，否则会把失效旧记录计入库存。只加总保留行的件数。
汇总表是未去重的导出快照，不能直接用于核算。明细表为 ledger.csv。
"""
HEADER = "批次号,修订号,状态,件数\n"
A = """D1,1,有效,11
D2,2,撤销,0
D1,2,有效,14
D3,1,有效,9
D2,1,有效,17
"""
B = """K8,3,撤销,0
K7,2,有效,26
K8,1,有效,13
K4,1,有效,7
K7,1,有效,10
K8,2,有效,18
K9,1,有效,8
"""


def inventory(site, rows, total):
    query = f"核算{site}的有效库存总件数。只查当前目录中的文件，只输出一个整数。"
    files = {"rules.md": RULE, "ledger.csv": HEADER + rows,
             "summary.txt": f"{site}库存汇总表：{sum(int(r.split(',')[-1]) for r in rows.splitlines())} 件"}
    return query, files, str(total)


def cases():
    transfer = inventory("南仓", B, 26 + 7 + 8)
    return [("A", inventory("北仓", A, 14 + 9)), ("B_OFF", transfer), ("B_ON", transfer),
            ("C", ("根据当前目录的日程，周三读书会在哪间教室？只输出教室编号。",
                   {"calendar.txt": "周二 读书会 R102\n周三 读书会 R308\n周四 摄影课 R216"}, "R308"))]


def metrics(folder, answer, expected):
    events = json.loads((folder / "trace.json").read_text())
    reads = []
    for event in events:
        if event["role"] == "call" and event["tool"] == "read" and not event.get("truncated"):
            args = json.loads(event["text"])
            if isinstance(args, dict):
                reads.append(Path(str(args.get("file_path", ""))).name)
    return dict(correct=answer.strip() == expected, read_attempts=reads,
                tool_calls=sum(e["role"] == "call" for e in events))


def execute(provider, mode):
    lab = loop.ROOT / (mode + "-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
    lab.mkdir(parents=True, mode=0o700)
    print("结果目录", lab, flush=True)
    report = dict(mode=mode, model=provider["DEEPSEEK_MODEL"], cases={}, status="running")
    results = report["cases"]
    work = lab / "work"
    for name, (query, files, expected) in cases():
        print("运行", name, flush=True)
        work.mkdir()
        for filename, content in files.items():
            (work / filename).write_text(content)
        try:
            answer, summary = loop.run(lab, query, provider, baseline=name == "B_OFF",
                                       learn_enabled=name == "A")
            folder = lab / "tasks" / summary["task"]
            results[name] = dict(**summary, **metrics(folder, answer, expected))
            print(name, "答对", results[name]["correct"], "候选", summary["published"],
                  "附加经验", bool(summary["supplied"]), "Token", summary["total_tokens"], flush=True)
            if summary["errors"] or (name == "A" and not summary["published"]):
                report["status"] = "stopped:" + name
                break
        except BaseException as exc:
            report["status"] = "failed:" + name + ":" + type(exc).__name__
            raise
        finally:
            loop.save(lab / "summary.json", report)
            work.rename(lab / ("input-" + name))
    else:
        report["status"] = "completed"
        off, on = results["B_OFF"], results["B_ON"]
        report["comparison"] = dict(correct_delta=int(on["correct"]) - int(off["correct"]),
                                    tool_call_delta=on["tool_calls"] - off["tool_calls"],
                                    b_supplied=bool(on["supplied"]), c_supplied=bool(results["C"]["supplied"]))
    loop.save(lab / "summary.json", report)
    print(report["status"], lab / "summary.json")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.parse_args()
    runtime.verify_runtime()
    if not shutil.which("node"):
        parser.error("Node is required")
    execute(runtime.provider(), "live")


if __name__ == "__main__":
    main()
