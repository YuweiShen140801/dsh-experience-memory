"""E1-01 轨迹经验提取

Frozen 10-session extraction pilot. Only 'run' invokes DSH."""
import argparse
from collections import Counter
import fcntl
from hashlib import sha256
import json
import re
from pathlib import Path

from experiments.extraction import pilot
from experiments.common import trace_io

GROUP = "pilot04"
MODEL = "DeepSeek-V4.1-Flash"
PROMPT_HASH = "60147a67eaf06afd38d1fd9522ff27518ba1f7edbd2cf9fca4c81655bf4f3440"
INDEX_HASH = "454b9179810762afde2ca0f1c69553af1fb825b6073ccf949156e4033df3bac9"
# Zero-based offsets in the frozen index. Descriptions and controls stay local.
SELECTION = {
    62: "界面参数调整", 120: "构建与冒烟测试排查", 12: "无工具执行的代码问答",
    29: "资料检索", 119: "界面刷新故障", 2: "多轮界面适配",
    28: "只有工具调用的查询任务", 98: "类型错误修复", 99: "架构可行性分析", 127: "跨包路径配置",
}
CONTROLS = {12, 28}


def digest(raw):
    return sha256(raw).hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def files():
    return [pilot.PROMPTS["v4"], "no-tools.patch.yml", "provider.patch.yml"]


def config():
    # Keep the original filenames as frozen manifest keys.
    hashes = {name: digest((pilot.BASE / ("common" if name.endswith(".yml") else "extraction") / name).read_bytes())
              for name in files()}
    pilot.check(hashes[files()[0]] == PROMPT_HASH, "v4 prompt changed")
    return hashes


def history():
    for path in sorted((pilot.BASE / "runs").glob("*/run.json")):
        yield path.parent, read(path)


def prepare(root):
    raw_index = (pilot.BASE / "datasets/pilot01/index.json").read_bytes()
    pilot.check(digest(raw_index) == INDEX_HASH, "Source index changed")
    index = json.loads(raw_index)
    used = {meta["session"] for _, meta in history()}
    plan = dict(group=GROUP, prompt="v4", model=MODEL, config=config(), cases=[])
    samples = []
    for offset, label in SELECTION.items():
        item = index[offset]
        sid = item["session_id"]
        pilot.check(sid not in used, "Repeated session")
        used.add(sid)
        trace = trace_io.load_trace(root, item)
        parents = Counter(p for p in trace["parents"].values() if p)
        pilot.check(all(n == 1 for n in parents.values()), "Branched trace")
        events = trace["events"]
        lookup = {e["id"]: e for e in events}
        pilot.check(len(lookup) == len(events), "Duplicate event ID")
        for event in events:
            event["text"] = re.sub("woxqaq", "<owner>", event["text"], flags=re.I)
            if event["role"] == "result":
                event["error"] = {"ok": False, "unknown": None}.get(event["status"], True)
        results = [e["id"] for e in events if e["role"] == "result" and e["text"].strip()]
        if results:
            trace_io.resolve_evidence(results, lookup)
        pilot.check((not results) == (offset in CONTROLS), "Unexpected evidence availability")
        sample = dict(**item, split="pilot04", format="normalized-v1", events=events)
        samples.append(sample)
        plan["cases"].append(dict(index=offset, topic=label, session=sid, harness=item["harness"],
            expect_empty=offset in CONTROLS, visible_results=len(results),
            truncated_events=sum(bool(e.get("truncated")) for e in events),
            input_chars=len(pilot.task_text((pilot.BASE / "extraction" / files()[0]).read_text(encoding="utf-8"), sample))))
    target = pilot.BASE / "datasets" / GROUP
    target.mkdir(exist_ok=False)
    (target / "inputs").mkdir()
    for n, (case, sample) in enumerate(zip(plan["cases"], samples), 1):
        path = target / "inputs" / f"{n:02d}.json"
        pilot.dump(path, sample)
        case["sha256"] = digest(path.read_bytes())
    pilot.dump(target / "cases.json", plan)
    print("已冻结", len(samples), "条样本。")


def load_batch(plan):
    pilot.check((plan["group"], plan["prompt"], plan["model"], plan["config"])
                == (GROUP, "v4", MODEL, config()), "Batch configuration changed")
    pilot.check([c["index"] for c in plan["cases"]] == list(SELECTION), "Case list changed")
    prompt = (pilot.BASE / "extraction" / files()[0]).read_text(encoding="utf-8")
    index = (pilot.BASE / "datasets/pilot01/index.json").read_bytes()
    pilot.check(digest(index) == INDEX_HASH, "Source index changed")
    originals = json.loads(index)
    samples = {}
    for n, case in enumerate(plan["cases"], 1):
        raw = (pilot.BASE / "datasets" / GROUP / "inputs" / f"{n:02d}.json").read_bytes()
        sample = json.loads(raw)
        sid = case["session"]
        pilot.check(digest(raw) == case["sha256"] and sid == sample["session_id"] and sid not in samples
                    and all(sample[k] == v for k, v in originals[case["index"]].items())
                    and case["expect_empty"] == (case["index"] in CONTROLS), "Sample changed")
        samples[sid] = raw
    return prompt, samples


def previous(samples):
    records = {}
    for folder, meta in history():
        sid = meta["session"]
        if sid not in samples:
            continue
        pilot.check(meta["group"] == GROUP and sid not in records
                    and meta["sample_sha256"] == digest(samples[sid])
                    and meta["prompt_sha256"] == PROMPT_HASH and meta["configured_model"] == MODEL
                    and meta["configured_provider"] == "pem-gateway", "Session already used or changed")
        records[sid] = (folder, meta)
    return records


def report(plan, records):
    checked = controls = nonempty = candidates = tokens = with_usage = ms = 0
    for case in plan["cases"]:
        entry = records.get(case["session"])
        if not entry:
            continue
        folder, meta = entry
        ms += meta["elapsed_ms"]
        if (folder / "response.json").exists():
            usage = read(folder / "response.json")["usage"]
            if usage and all(isinstance(u, dict) and type(u.get("totalTokens")) is int for u in usage):
                tokens += sum(u["totalTokens"] for u in usage)
                with_usage += 1
        if meta.get("status") == "checked" and (folder / "candidates.json").exists():
            checked += 1
            candidates += meta["count"]
            if case["expect_empty"]:
                controls += meta["count"] == 0
            else:
                nonempty += meta["count"] > 0
    print(f"已尝试 {len(records)}/10，校验通过 {checked}，待检查 {len(records)-checked}，候选 {candidates} 条。")
    print(f"有证据样本通过且非空 {nonempty}/8，无证据样本通过且为空 {controls}/2。")
    print(f"累计 {ms/1000:.1f} 秒，已记录 {tokens} Token（{with_usage} 个会话有用量数据）。")


def batch(run=False):
    with (pilot.BASE / "datasets" / GROUP / "cases.json").open("rb") as stream:
        # One runner at a time, including when invoked twice from different shells.
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        plan = json.load(stream)
        prompt, samples = load_batch(plan)
        records = previous(samples)
        env = pilot.headless_env()
        pilot.check(env["DEEPSEEK_MODEL"] == MODEL, "Model changed")
        if not run:
            print(f"离线检查通过，待提交 {len(samples)-len(records)}/10。")
            if records:
                report(plan, records)
            return
        for n, (sid, raw) in enumerate(samples.items(), 1):
            if sid in records:
                print(f"{n}/10 已有运行记录，跳过。")
                continue
            print(f"{n}/10 提交新会话。", flush=True)
            try:
                pilot.submit(raw, "v4", prompt, env, GROUP)
            except SystemExit as exc:
                saved = previous(samples).get(sid)
                # A malformed model answer is a measured outcome. Stop on CLI/transport errors.
                if not saved or saved[1].get("returncode") != 0 or not (saved[0] / "response.json").exists():
                    raise
                if read(saved[0] / "response.json")["tools"]:
                    raise
                print(exc, "已记录，继续下一条。")
        records = previous(samples)
        report(plan, records)
        if any(meta.get("status") != "checked" for _, meta in records.values()):
            raise SystemExit("部分样本未通过，已保留原始结果，无需重试。")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="action", required=True)
    sub.add_parser("prepare").add_argument("root", type=Path)
    sub.add_parser("check")
    sub.add_parser("run")
    args = cli.parse_args()
    if args.action == "prepare":
        prepare(args.root)
    else:
        batch(run=args.action == "run")
