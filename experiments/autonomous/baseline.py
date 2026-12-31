"""Frozen PEM v0.7.0 extraction baseline. Offline unless --live is explicit."""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import http.client
import urllib.request
import urllib.error

from . import runtime, trace_batch as traces
from .extraction import redact

LAB = runtime.BASE / "runs/baseline-v070-20261229T111329779879Z"
# Fixed without looking at model answers. Two consecutive trigger points per unbranched source.
SAMPLE = ("0035ed3", "113f923", "ce457a5", "b52d6e9")
SKIP = '{"action":"skip","reason":"offline"}'
CODE = ("baseline_host.mjs", "trace_events.mjs", "baseline.py", "trace_batch.py", "extraction.py", "runtime.py")


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def digest(raw):
    return sha256(raw).hexdigest()


def save(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(encode(value)+"\n")
    temp.replace(path)


def read(path):
    return json.loads(path.read_text())


def check(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def inputs(lab):
    frozen = lab/"frozen"
    hashes = read(lab/"baseline.json")["sha256"]
    for name, expected in hashes.items():
        check(digest((frozen/name).read_bytes()) == expected, "Frozen bundle or index changed")
    manifest = read(frozen/"manifest.json")
    for entry in manifest:
        check(digest((traces.DATA/entry["file"]).read_bytes()) == entry["source"], "Source changed")
    expected = defaultdict(dict)
    with (frozen/"turns.jsonl").open() as fh:
        for line in fh:
            r = json.loads(line)
            expected[r["source"]][str(r["node"])] = r["default"]
    return manifest, expected


def make_plan(manifest, expected):
    sample = []
    all_keys = []
    for entry in manifest:
        sid = entry["source"]
        keys = [sid+"-"+node for node,row in expected[sid].items() if row["requests"]]
        all_keys.extend(keys)
        if sid[:7] in SAMPLE:
            check(entry['paths']==1 and len(keys)>=2, "Pilot source must have two triggers on one path")
            sample.extend(keys[:2])
    sample.sort(key=lambda k:SAMPLE.index(k[:7]))
    check(len(sample)==8 and len(set(all_keys))==len(all_keys)==386, "Wrong P01 manifest")
    return sample+[k for k in all_keys if k not in sample]


def expansion(keys, manifest):
    """Keep the pilot and select prefixes without consulting model outputs."""
    harness = {m["source"]:m["harness"] for m in manifest}
    selected = list(keys[:8])
    counts = Counter()
    for pi in (True, False):
        added = 0
        for key in keys[8:]:
            source = key.split("-")[0]
            if (harness[source]=="pi") != pi or counts[source] >= 3:
                continue
            selected.append(key)
            counts[source] += 1
            added += 1
            if added == 21:
                break
        check(added == 21, "Insufficient sources")
    check(len(set(selected)) == 50, "Duplicate expansion keys")
    return selected


def compare50(root, keys, manifest):
    harness = {m["source"]:m["harness"] for m in manifest}
    def stats(group):
        rows = [read(root/k/"result.json") for k in group if (root/k/"result.json").exists()]
        return dict(planned=len(group), completed=len(rows),
                    decisions=dict(Counter(r["decision"] for r in rows)),
                    writes=dict(Counter(r["applied"] for r in rows)),
                    existing_context=sum(bool(r["existing"]) for r in rows),
                    tokens=sum(r["usage"].get("total_tokens") or 0 for r in rows),
                    elapsed_ms=sum(r["elapsed_ms"] for r in rows))
    report = dict(pilot=stats(keys[:8]), added=stats(keys[8:]))
    for label in ("pi-web","agent-traces"):
        report[label]=stats([k for k in keys if (harness[k.split("-")[0]]=="pi")==(label=="pi-web")])
    save(root/"comparison-50.json",report)


def clean(value):
    if isinstance(value,str):
        return redact(value)
    if isinstance(value,list):
        return [clean(v) for v in value]
    if isinstance(value,dict):
        return {k:clean(v) for k,v in value.items()}
    return value


def payload(req, model):
    packet = req["packet"]
    # Preserve native IDs exactly. Redact only the text leaving the local process.
    for event in packet["evidence"]:
        for k in ("args","output","text"):
            if k in event:
                event[k]=redact(event[k])
    packet["task"]=redact(packet["task"])
    for item in packet["existing"]:
        for k in ("title","when","unless","steps","checks"):
            item[k]=clean(item[k])
    return dict(model=model,max_tokens=req["maxTokens"],messages=[
        dict(role="system",content=req["system"]),dict(role="user",content=encode(packet))])


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


def submit(provider, body):
    url=provider["DEEPSEEK_BASE_URL"].rstrip("/")+"/chat/completions"
    request=urllib.request.Request(url,data=encode(body).encode(),headers={
        "Content-Type":"application/json","Authorization":"Bearer "+provider["DEEPSEEK_API_KEY"]})
    with urllib.request.build_opener(NoRedirect()).open(request,timeout=60) as response:
        data=json.load(response)
    choice=data["choices"][0]
    # Never retain private reasoning or authentication fields.
    return dict(content=choice["message"].get("content"),finish=choice["finish_reason"],
                usage=data.get("usage") or {},model=data.get("model"))


def request_error(exc):
    if isinstance(exc,urllib.error.HTTPError):
        return f"http_{exc.code}"
    cause=getattr(exc,"reason",exc)
    if isinstance(cause,TimeoutError):
        return "timeout"
    if isinstance(cause,http.client.RemoteDisconnected):
        return "disconnected"
    if isinstance(exc,(OSError,http.client.HTTPException)):
        return "network_error"
    return "invalid_response"


def saved_error(folder):
    if not (folder/"failure.json").is_file() or (folder/"response.json").exists():
        return None
    info=read(folder/"failure.json")
    if info.get("stage")=="request":
        return info["decision"]
    if info.get("error")=="RemoteDisconnected":
        return "disconnected"
    if info.get("error")=="HTTPError" and (folder/"http.json").is_file():
        http=read(folder/"http.json")
        check(http["input_hash"]==digest(encode(read(folder/"input.json")).encode()),"HTTP input changed")
        return f"http_{http['status']}"
    return None


def classify(response,elapsed):
    finish=response.get("finish")
    if finish=="length":
        return "truncated"
    if elapsed>=30000:
        return "deadline"
    if finish!="stop" or not isinstance(response.get("content"),str):
        return "invalid_response"
    raw=response["content"].strip()
    if raw.startswith("```"):
        raw=raw.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    try:
        action=json.loads(raw).get("action")
    except (ValueError,AttributeError,RecursionError):
        return "invalid"
    return action if action in ("skip","add","merge","supersede") else "invalid"


def known_length(folder):
    # The old runner aborted after persisting an incomplete gateway response.
    return (not (folder/"result.json").exists()
            and (folder/"input.json").is_file() and (folder/"response.json").is_file()
            and read(folder/"response.json").get("finish")=="length")


def summary(root, keys, mode):
    records=[]
    failed=[]
    for key in keys:
        folder=root/key
        path=folder/"result.json"
        if path.exists():
            records.append(read(path))
        elif folder.exists():
            response=folder/"response.json"
            failed.append((key,read(response) if response.exists() else {}))
    usages=[r["usage"].get("total_tokens") for r in records]
    usages.extend(r.get("usage",{}).get("total_tokens") for _,r in failed)
    problems=[r["key"] for r in records if r["decision"]!="skip" and r["applied"]=="none"]
    problems.extend(k for k,_ in failed)
    status="incomplete"
    if len(records)==len(keys):
        status="complete_with_anomalies" if problems else "complete"
    report=dict(mode=mode,planned=len(keys),completed=len(records),status=status,
                remaining=len(keys)-len(records)-len(failed),
                responses=sum((root/key/"response.json").exists() for key in keys),
                unresolved=[k for k,_ in failed],
                decisions=dict(Counter(r["decision"] for r in records)),
                written=dict(Counter(r["applied"] for r in records)),
                tiers=dict(Counter(r["trust"] for r in records if r.get("trust"))),
                anomalies=problems,
                tokens=sum(u for u in usages if isinstance(u,int)),
                missing_usage=sum(u is None for u in usages),
                call_ms=sum(r["elapsed_ms"] for r in records),
                estimated_ms_count=sum(bool(r.get("estimated_ms")) for r in records),
                existing_context=sum(bool(r["existing"]) for r in records))
    save(root/"summary.json",report)
    return report


def interact(proc,root,scope,group,selected,seen,model,call):
    def send(obj):
        proc.stdin.write(encode(obj)+"\n")
        proc.stdin.flush()
    def receive():
        line=proc.stdout.readline()
        check(line,"Native adapter stopped")
        return json.loads(line)

    snapshot=[]
    send(group)
    while True:
        req=receive()
        if req.get("done"):
            return
        key=scope+"-"+req["node"]
        check(key in selected,"Unplanned request, stopping")
        folder=root/key
        body=payload(req,model)
        signature=digest(encode(body).encode())
        if (folder/"result.json").exists():
            saved=read(folder/"result.json")
            check(saved["input_hash"]==signature,"Cache mismatch, refusing duplicate submission")
            snapshot=saved["store"]
            send(dict(content=SKIP,restore=snapshot))
            check(receive().get("reused"),"Snapshot restore failed")
        else:
            error=saved_error(folder)
            recovered=known_length(folder) or bool(error)
            if recovered:
                check(read(folder/"input.json")==body,"Saved partial response has a different input")
            else:
                folder.mkdir()
                save(folder/"input.json",body)
            started=time.monotonic()
            try:
                if recovered:
                    response={} if error else read(folder/"response.json")
                    source=folder/("failure.json" if error else "response.json")
                    elapsed=round(1000*(source.stat().st_mtime-(folder/"input.json").stat().st_mtime))
                else:
                    try:
                        response=call(body)
                        if not isinstance(response,dict):
                            raise ValueError("Non-object response")
                    except (OSError,http.client.HTTPException,ValueError,KeyError,IndexError,
                            TypeError,AttributeError,RecursionError) as exc:
                        # Only a single provider call is isolated. Never swallow local I/O
                        # failures, protocol drift or an explicit keyboard interruption.
                        error=request_error(exc)
                        if isinstance(exc,urllib.error.HTTPError):
                            save(folder/"http.json",dict(status=exc.code,source="gateway",input_hash=signature))
                        save(folder/"failure.json",dict(error=type(exc).__name__,stage="request",decision=error))
                        response={}
                    else:
                        save(folder/"response.json",response)
                    elapsed=round((time.monotonic()-started)*1000)
                finish=response.get("finish")
                decision=error or classify(response,elapsed)
                if decision not in ("skip","add","merge","supersede"):
                    # No mutation. Keep the previous snapshot for later turns and branches.
                    send(dict(content=SKIP,restore=snapshot))
                    check(receive().get("reused"),"Snapshot restore failed")
                    result=dict(node=req["node"],store=snapshot,before=len(snapshot),applied="none")
                    print(key[:7],req["node"],decision,"no retry",flush=True)
                else:
                    send(dict(content=response["content"]))
                    result=receive()
                    check(result["node"]==req["node"],"Mismatched result")
                    snapshot=result["store"]
                usage=response.get("usage")
                if not isinstance(usage,dict) or not isinstance(usage.get("total_tokens"),int):
                    usage={}
                result.update(key=key,input_hash=signature,decision=decision,usage=usage,elapsed_ms=elapsed,
                              route=req["packet"]["route"],existing=len(req["packet"]["existing"]),
                              estimated_ms=recovered,finish=finish)
                save(folder/"result.json",result)
                if len(selected)<=8 or (len(seen)+1)%20==0:
                    print(len(seen)+1, key[:7],decision,result["applied"],flush=True)
                if result.get("warning"):
                    print(key[:7],req["node"],"plugin warning:",result["warning"],flush=True)
            except BaseException as exc:
                if not (folder/"failure.json").exists():
                    save(folder/"failure.json",dict(error=type(exc).__name__))
                raise
        seen.add(key)


def execute(lab,mode,limit,model,call):
    runtime.verify_runtime()
    manifest,expected=inputs(lab)
    keys=make_plan(manifest,expected)
    code={f:digest((runtime.BASE/f).read_bytes()) for f in CODE}
    stamp=dict(keys=keys,code=code,model=model,baseline=digest((lab/"baseline.json").read_bytes()))
    if mode=="prepare":
        check(not (lab/"plan.json").exists(),"Already prepared")
        for filename in ("baseline_host.mjs","trace_events.mjs"):
            shutil.copyfile(runtime.BASE/filename,lab/filename)
    else:
        original=read(lab/"plan.json")
        if original!=stamp:
            # Retain the original plan and pin a separate runner-only revision.
            old=digest((lab/"before-resume/baseline.py").read_bytes())
            check(original==dict(stamp,code=dict(code,**{"baseline.py":old})),
                  "Frozen adapter, model or plan changed")
            previous=read(lab/"plan-resume.json")
            if previous!=stamp:
                archived=digest((lab/"before-50/baseline.py").read_bytes())
                check(previous==dict(stamp,code=dict(code,**{"baseline.py":archived})),
                      "Frozen resume runner changed")
                check(read(lab/"plan-50.json")==dict(stamp,selected=expansion(keys,manifest)),
                      "Frozen expansion changed")
    for filename in ("baseline_host.mjs","trace_events.mjs"):
        check(digest((lab/filename).read_bytes())==code[filename],"Worker changed")
    keys=expansion(keys,manifest) if limit==50 else keys[:limit]
    selected=set(keys)
    root=lab/mode
    root.mkdir(exist_ok=True,mode=0o700)
    if mode=="live" and limit==50:
        check(all((root/k/"result.json").is_file() for k in keys[:8]),
              "Missing pilot result: refusing additional submissions")
    seen=set()
    for key in keys:
        folder=root/key
        result=folder/"result.json"
        resolved=result.exists() and (not (folder/"failure.json").exists() or
                    (saved_error(folder) and read(result).get("decision")==saved_error(folder)) or
                    (read(result).get("decision")=="truncated" and read(folder/"response.json")["finish"]=="length"))
        check(not folder.exists() or resolved or known_length(folder) or saved_error(folder),
              "Incomplete previous request, no automatic retry: "+key)
    exe=runtime.DSH_BIN.parents[4]/"MacOS/DeepSeek Harness"
    command=[exe,"--import",lab/"frozen/plugin/integration/desktop-peers.mjs",lab/"baseline_host.mjs"]
    env=dict(ELECTRON_RUN_AS_NODE="1",PATH=os.environ["PATH"],DSH_HOME=str(lab/"empty"))
    print(root,flush=True)
    with subprocess.Popen(command,env=env,text=True,stdin=subprocess.PIPE,stdout=subprocess.PIPE) as proc:
        try:
            for entry in sorted(manifest,key=lambda e:next((i for i,k in enumerate(keys) if k.startswith(e["source"])),len(keys))):
                sid=entry["source"]
                if not any(k.startswith(sid) for k in keys):
                    continue
                raw=(traces.DATA/entry["file"]).read_bytes()
                check(digest(raw)==sid,"Input drift")
                turns,paths,_=traces.normalize(*traces.graph(entry["harness"],raw))
                for path in paths:
                    end=max((i+1 for i,k in enumerate(path) if sid+"-"+k in selected),default=0)
                    if end:
                        prefix=path[:end]
                        group=dict(scope=sid,path=prefix,turns={k:turns[k] for k in prefix},expected=expected[sid])
                        interact(proc,root,sid,group,selected,seen,model,call)
            check(seen==selected,"Missing requests")
            proc.stdin.write('{"exit":true}\n')
            proc.stdin.close()
            check(proc.wait(timeout=10)==0,"Worker failed")
        finally:
            if proc.poll() is None:
                proc.kill()
            report=summary(root,keys,mode)
            if limit==50:
                compare50(root,keys,manifest)
            print(report,flush=True)
    if mode=="prepare":
        save(lab/"plan.json",stamp)
    return report


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    flags=parser.add_mutually_exclusive_group(required=True)
    flags.add_argument("--prepare",action="store_true")
    flags.add_argument("--live",action="store_true")
    flags.add_argument("--offline",action="store_true")
    parser.add_argument("--limit",type=int,choices=[8,50,386],default=8)
    args=parser.parse_args()
    os.umask(0o077)
    if args.live:
        provider=runtime.provider()
        execute(LAB,"live",args.limit,provider["DEEPSEEK_MODEL"],lambda body:submit(provider,body))
    else:
        execute(LAB,"prepare" if args.prepare else "offline",386 if args.prepare else args.limit,
                "DeepSeek-V4.1-Flash",lambda body:dict(content=SKIP,finish="stop",usage={"total_tokens":0}))
