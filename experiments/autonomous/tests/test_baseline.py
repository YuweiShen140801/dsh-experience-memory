"""Model-free integration checks against the frozen, private P01 manifest."""
import json
import tempfile
from pathlib import Path
import unittest

from experiments.autonomous import baseline as b


@unittest.skipUnless((b.LAB/"plan.json").is_file(),"requires local baseline freeze")
class Baseline(unittest.TestCase):
    def test_mock_pilot_and_reuse(self):
        self.exercise("merge")

    def test_alternate_supersede(self):
        self.exercise("supersede")

    def exercise(self, change):
        calls=[]
        def model(body):
            packet=json.loads(body["messages"][1]["content"])
            calls.append(packet["scope"])
            candidates=packet["existing"]
            prefix="库存"
            record=dict(action="add",kind="method",title="核对"+prefix,
                        when=packet['task'][:100],steps=["核对范围和状态"],checks=["比较合计"],
                        basis="模拟测试",refs=[next((r['id'] for r in packet['evidence']
                            if r.get("ok") and not r.get('truncated')), 'a1')])
            if len(calls)==2:
                self.assertEqual(len(candidates),1)
                record.update(action=change,targetId=candidates[0]["id"],steps=["切换到新口径"])
            elif len(calls)%2:
                self.assertFalse(candidates)
            if len(calls)>3:
                record=dict(action="skip",reason="mock")
            return dict(content=json.dumps(record),finish="stop",usage={"total_tokens":100})

        mode=Path(tempfile.mkdtemp(dir=b.LAB,prefix="mock-")).name
        result=b.execute(b.LAB,mode,8,"DeepSeek-V4.1-Flash",model)
        self.assertEqual(len(calls),8)
        self.assertEqual(len(set(calls)),4)
        self.assertEqual(result["written"],{"add":2,change:1,"none":5})
        cached=b.execute(b.LAB,mode,8,"DeepSeek-V4.1-Flash",lambda _:self.fail("double billing"))
        self.assertEqual(cached,result)

    def test_interrupted_length_recovery(self):
        import shutil
        original=b.LAB/"before-resume/live"
        if not original.is_dir():
            self.skipTest("requires archived length stop")
        root=Path(tempfile.mkdtemp(dir=b.LAB,prefix="mock-resume-"))
        shutil.copytree(original,root,dirs_exist_ok=True)
        model=b.read(b.LAB/"plan.json")["model"]
        keys=b.read(b.LAB/"plan.json")["keys"][:8]
        calls=[]
        def stub(body):
            calls.append(body)
            return dict(content=b.SKIP,finish="stop",usage={"total_tokens":10})
        report=b.execute(b.LAB,root.name,8,model,stub)
        self.assertEqual(len(calls),6)
        self.assertEqual(report["decisions"],{"skip":7,"truncated":1})
        self.assertEqual(report["tokens"],9398)
        self.assertEqual(report["status"],"complete_with_anomalies")
        self.assertEqual(b.read(root/keys[1]/"result.json")["store"],[])
        self.assertTrue((root/keys[1]/"failure.json").exists())
        self.assertEqual(b.execute(b.LAB,root.name,8,model,stub),report)
        self.assertEqual(len(calls),6)

    def test_length_does_not_erase_prior_memory(self):
        model=b.read(b.LAB/"plan.json")["model"]
        root=Path(tempfile.mkdtemp(dir=b.LAB,prefix="mock-length-"))
        keys=b.read(b.LAB/"plan.json")["keys"][:2]
        calls=[]
        def stub(body):
            calls.append(body)
            if len(calls)==2:
                return dict(content='{"action":"ad',finish="length",usage={"total_tokens":20})
            packet=json.loads(body["messages"][1]["content"])
            record=dict(action="add",kind="method",title="核对",when="核查时",steps=["检查"],
                        checks=["比较"],basis="模拟",refs=["r3"])
            return dict(content=json.dumps(record),finish="stop",usage={"total_tokens":10})
        report=b.execute(b.LAB,root.name,2,model,stub)
        self.assertEqual(report["tokens"],30)
        stores=[b.read(root/key/"result.json")["store"] for key in keys]
        self.assertEqual(len(stores[0]),1)
        self.assertEqual(stores[0],stores[1])

    @unittest.skipUnless((b.LAB/"plan-50.json").exists(), "requires frozen expansion")
    def test_expand_from_eight(self):
        import shutil
        from collections import Counter
        plan=b.read(b.LAB/"plan-50.json")
        keys=plan["selected"]
        root=Path(tempfile.mkdtemp(dir=b.LAB,prefix="mock-expand-"))
        self.assertEqual(keys[:8],plan["keys"][:8])
        self.assertEqual(len(set(keys)),50)
        self.assertLessEqual(max(Counter(k.split("-")[0] for k in keys[8:]).values()),3)
        for k in keys[:8]:
            shutil.copytree(b.LAB/"live"/k, root/k)
        requests=[]
        def fake(body):
            requests.append(body)
            return dict(content=b.SKIP,finish="stop",usage={"total_tokens":10})
        report=b.execute(b.LAB,root.name,50,plan["model"],fake)
        self.assertEqual(len(requests),42)
        self.assertEqual(report["tokens"],24442+420)
        comp=b.read(root/"comparison-50.json")
        self.assertEqual([comp[k]["completed"] for k in ("pilot","added","pi-web","agent-traces")],[8,42,25,25])
        self.assertEqual(b.execute(b.LAB,root.name,50,plan["model"],fake),report)
        self.assertEqual(len(requests),42)

    def test_row_errors_continue_without_resubmission(self):
        import http.client
        import urllib.error
        root=Path(tempfile.mkdtemp(dir=b.LAB,prefix="mock-row-errors-"))
        model=b.read(b.LAB/"plan.json")["model"]
        failures=[http.client.RemoteDisconnected(),TimeoutError(),
                  urllib.error.HTTPError("mock",503,"failed",{},None),
                  urllib.error.URLError("offline"),ValueError("bad JSON")]
        calls=[]
        def fake(body):
            calls.append(1)
            if failures:
                raise failures.pop(0)
            return dict(content="{" if len(calls)==6 else b.SKIP,finish="stop",usage={"total_tokens":10})
        report=b.execute(b.LAB,root.name,8,model,fake)
        self.assertEqual(report["decisions"],dict(disconnected=1,timeout=1,http_503=1,
            network_error=1,invalid_response=1,invalid=1,skip=2))
        self.assertEqual((report["tokens"],report["missing_usage"]),(30,5))
        self.assertEqual(b.execute(b.LAB,root.name,8,model,fake),report)
        self.assertEqual(len(calls),8)
