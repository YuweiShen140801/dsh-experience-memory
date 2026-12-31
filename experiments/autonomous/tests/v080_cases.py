"""Synthetic host fixtures. Execute the operation and independently check its effects.
Only this file knows the test domains. Expected dispositions live outside the inputs.
"""
from copy import deepcopy
from dataclasses import replace
import json
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP, ROUND_UP
import sqlite3

from ..v080.binding import Task, fingerprint
from ..v080.capture import dump

DOMAINS = {
    'sql': ('版本排序','run_tests','order by version','order by cast(version as integer)','order by version desc'),
    'billing': ('分币结算','reconcile','truncate','half-up','up'),
    'dispatch': ('工单派发','validate','arrival','deadline','priority'),
}


def evaluate(domain, policy, seed):
    """Actual outputs vs independent oracles, including one check that can pass alone."""
    if domain=='sql':
        values = [str(seed+1), str(seed+20), str(seed+4)]
        db = sqlite3.connect(':memory:')
        try:
            db.execute('create table releases(version text)')
            db.executemany('insert into releases values (?)', [(x,) for x in values])
            # Only fixed fixture clauses. No input from a trace, model or user.
            assert policy in DOMAINS['sql'][2:]
            got = [r[0] for r in db.execute('select version from releases '+policy)]
        finally:
            db.close()
        return {'coverage':sorted(got)==sorted(values), 'order':got==sorted(values,key=int)}
    if domain=='billing':
        mode = {'truncate':ROUND_DOWN,'half-up':ROUND_HALF_UP,'up':ROUND_UP}[policy]
        def compare(mills):
            cents = (Decimal(mills)/10).quantize(Decimal(1),rounding=mode)
            return cents==(mills+5)//10
        return {'whole':compare(1000+10*seed), 'ties':compare(1005+10*seed),
                'fraction':compare(1002+10*seed)}
    jobs = [dict(id=seed,arrival=1,deadline=9,priority=1),
            dict(id=seed+1,arrival=2,deadline=5,priority=3),
            dict(id=seed+2,arrival=3,deadline=7,priority=2)]
    if seed%2==0:
        jobs[0]['deadline'],jobs[1]['deadline'],jobs[2]['deadline'] = 13,2,6
        jobs[0]['priority'],jobs[2]['priority'] = 2,1
        jobs.reverse()
    got = sorted(jobs,key=lambda job:job[policy])
    return {'coverage':len({j['id'] for j in got})==3,
            'first':got[0]['id']==seed+1, 'last':got[-1]['id']==seed}


def fixture(domain='sql', seed=1, *, wrong=False, prior=False, verify=True, turn=1, session='one'):
    goal,checker,old,correct,bad = DOMAINS[domain]
    value = bad if wrong else correct
    target = domain+'-'+str(seed)
    task = Task('ws',session,'main',turn,'job-'+target,fingerprint(domain,seed),target,
                domain+'-v1',goal,checker,domain+'-acceptance',tuple(evaluate(domain,old,seed)))
    events = []
    def emit(tool,args,result,error=False):
        n = len(events)//2+1
        events.extend([dict(kind='call',step=n,id='call-'+str(n),tool=tool,args=args),
                       dict(kind='result',step=n,id='call-'+str(n),text=dump(result),error=error)])
        return 'r'+str(n)
    def revision(policy):
        return 'rev-'+fingerprint(target,policy)[:12]
    def check(policy):
        outcomes = evaluate(domain,policy,seed)
        return emit(checker,dict(target=target,suite=task.suite),
                    dict(target=target,suite=task.suite,revision=revision(policy),
                         checks={k:'pass' if v else 'fail' for k,v in outcomes.items()}))
    if prior:
        check(old)
    if domain=='sql':
        tool,args,location = 'edit',dict(oldText=old,newText=value),dict(path=target)
    else:
        tool,args,location = 'update',dict(field='policy',before=old,after=value),dict(resource=target)
    action = emit(tool,{**args,**location},dict(target=target,revision=revision(value)))
    proposal = dict(kind='strategy',operation=dict(tool=tool,**args),actionRefs=[action],
                    verificationRefs=[check(value)] if verify else [])
    raw = dict(query=f'处理「{target}」的「{goal}」',events=events,trusted=True,completed=True,injections=[])
    return task,raw,proposal


def feedback(task,n=3,negative=True):
    text = (f'纠正：「{task.target}」的「{task.goal}」方法错误。' if negative
            else f'确认：「{task.target}」的「{task.goal}」已通过。')
    return replace(task,turn=n),dict(query=text,events=[],trusted=True,completed=True,injections=[]),None


def checks_only(sample,n=2):
    task,raw,_ = deepcopy(sample)
    raw['events'] = raw['events'][-2:]
    return replace(task,turn=n),raw,None


def background(domain='sql',**kwargs):
    task,raw,_ = fixture(domain,seed=2,session='two',**kwargs)
    return task,raw,None


def variants(domain):
    # Each mutation starts from the very same successful execution.
    for name in ('other_target','other_suite','stale_revision','partial','empty','implicit','missing',
                 'truncated','same_step','repeated_id','fake_log','read','self_report','uncited',
                 'wrong_method','forged_ref','extra_step','action_error','omitted_action','reversed'):
        task,raw,p = fixture(domain)
        act,receipt,call,result = raw['events']
        if name=='other_target': call['args']['target']+='-other'
        if name=='other_suite': call['args']['suite']='compile-only'
        if name=='stale_revision': result['text']=result['text'].replace('rev-','stale-')
        if name=='partial': result['text']=result['text'].replace('"pass"','"fail"',1)
        if name=='empty': result['text']='{}'
        if name=='implicit': result['implicit']=True
        if name=='missing': del result['error']
        if name=='truncated': result['truncated']=True
        if name=='same_step': call['step']=result['step']=1
        if name=='repeated_id': call['id']=result['id']=act['id']
        if name=='fake_log': result['text']='example:\n12 passed\nerror: failed'
        if name=='read': call['tool']='read'
        if name=='self_report':
            raw['events'][2:]=[dict(kind='answer',step=2,text='已通过全部检查')]
            p['verificationRefs']=[]
        if name=='uncited': p['verificationRefs']=[]
        if name=='wrong_method': p['operation']['after' if domain!='sql' else 'newText']='other'
        if name=='forged_ref': p['verificationRefs']=['r99']
        if name=='extra_step': p['steps']=['unverified instruction']
        if name=='action_error': receipt['error']=True
        if name=='omitted_action': p['actionRefs']=[]
        if name=='reversed':
            raw['events']=[call,result,act,receipt]
            call['step']=result['step']=1
            act['step']=receipt['step']=2
            p['actionRefs'],p['verificationRefs']=['r2'],['r1']
        yield name,(task,raw,p)


def scenarios():
    """name, domain, family, ordered host input, expected outcome and changed item index."""
    for domain in DOMAINS:
        start = fixture(domain,verify=False)
        success = fixture(domain)
        yield 'verified',domain,'initial',[success],'active',0
        yield 'recovery',domain,'initial',[fixture(domain,prior=True)],'active',0
        yield 'bad_result',domain,'initial',[fixture(domain,wrong=True)],'blocked',None
        yield 'receipt_only',domain,'initial',[start],'blocked',None
        for name,case in variants(domain):
            yield name,domain,'initial',[case],'blocked',None
        yield 'later_check',domain,'later',[start,checks_only(success)],'active',0
        incomplete = deepcopy(success)
        incomplete[1]['events'][-1]['implicit'] = True
        yield 'fresh_after_implicit',domain,'later',[incomplete,checks_only(success)],'active',0
        yield 'new_task',domain,'background',[start,background(domain)],'active',0
        recovery = fixture(domain,prior=True,verify=False)
        yield 'same_failure',domain,'background',[recovery,background(domain,prior=True)],'active',0
        yield 'missing_failure',domain,'background',[recovery,background(domain)],'abstain',None
        alternate = background(domain,prior=True)
        prior = alternate[1]['events'][1]
        prior['text'] = prior['text'].replace('"pass"','"fail"',1)
        yield 'other_failure',domain,'background',[recovery,alternate],'abstain',None
        yield 'bad_result',domain,'background',[start,background(domain,wrong=True)],'abstain',None
        yield 'repeat',domain,'background',[start,background(domain,verify=False)],'abstain',None
        yield 'check_only',domain,'background',[start,checks_only(background(domain))],'abstain',None
        for key,value in [('workspace','another'),('task',start[0].task),('source',start[0].source),
                          ('scope','new-env'),('goal','different')]:
            t,r,p = background(domain)
            yield 'different_'+key,domain,'background',[start,(replace(t,**{key:value}),r,p)],'abstain',None
        wrong_start = fixture(domain,wrong=True,verify=False)
        yield 'wrong_method',domain,'background',[wrong_start,background(domain)],'abstain',None
        other = fixture(next(d for d in DOMAINS if d!=domain),turn=2)
        correct = feedback(start[0])
        yield 'interleaved',domain,'feedback',[success,other,correct],'disabled',0
        yield 'second',domain,'feedback',[success,other,feedback(other[0])],'disabled',1
        yield 'confirm',domain,'feedback',[start,other,feedback(start[0],negative=False)],'active',0
        yield 'ambiguous',domain,'feedback',[success,fixture(domain,turn=2),correct],'abstain',None
        yield 'unrelated',domain,'feedback',[success,feedback(other[0])],'abstain',None
        yield 'expired_window',domain,'feedback',[success,feedback(start[0],10)],'abstain',None
        for key,value in [('session','another'),('branch','fork')]:
            t,r,p = correct
            yield key,domain,'feedback',[success,(replace(t,**{key:value}),r,p)],'abstain',None
        for name,text in [('ambiguous_text','还是错了'),('negation','请不要'+correct[1]['query']),
                          ('quoted','日志示例：'+correct[1]['query'])]:
            t,r,p = correct
            yield name,domain,'feedback',[success,(t,dict(r,query=text),p)],'abstain',None
        t,r,_ = fixture(domain,turn=2,wrong=True)
        yield 'unrecorded_change',domain,'feedback',[success,(t,r,None),correct],'abstain',None
        yield 'failed_candidate',domain,'feedback',[success,(t,r,fixture(domain,wrong=True)[2]),correct],'abstain',None
        t,r,p = feedback(start[0])
        plain = f'{t.target}的{t.goal}方法错了。'
        yield 'plain',domain,'feedback',[success,other,(t,dict(r,query=plain),p)],'disabled',0
        yield 'assistant',domain,'feedback',[success,(t,dict(r,query='继续',events=[
            dict(kind='answer',text=r['query'],step=1)]),p)],'abstain',None
        t,r,p = background(domain)
        yield 'injected',domain,'background',[start,(t,dict(r,injections=['previous']),p)],'abstain',None
        yield 'other_target',domain,'later',[start,checks_only(fixture(domain,seed=2))],'abstain',None
        t,r,p = checks_only(success)
        r['events'][1]['text']=r['events'][1]['text'].replace('rev-', 'other-')
        yield 'stale',domain,'later',[start,(t,r,p)],'abstain',None
        yield 'duplicate',domain,'idempotence',[success,correct,correct],'duplicate',None
        for variant in ('fact','fabricated','repair','log','no_failure'):
            task,raw,_ = checks_only(fixture(domain,wrong=variant!='no_failure'))
            result = raw['events'][1]
            checks = json.loads(result['text'])['checks']
            key = next((k for k,v in checks.items() if v=='fail'),'missing')
            p = dict(kind='pitfall',failureRefs=['r1'],failureQuote='"'+key+'":"fail"')
            if variant=='fabricated': p['failureQuote']='"invented":"fail"'
            if variant=='repair': p['steps']=['try a different setting']
            if variant=='log': raw['events'][0]['tool']='read'
            yield variant,domain,'failure',[(task,raw,p)],('active' if variant=='fact' else 'blocked'),(0 if variant=='fact' else None)


def cli_scenarios(run):
    """Run an independent checker process. Never execute commands taken from traces."""
    from pathlib import Path
    import shlex
    import subprocess
    import sys
    checker = Path(__file__).with_name('v080_csv_check.py')
    (run/'check.py').write_bytes(checker.read_bytes())
    for label,delimiter in [('correct','|'),('wrong',',')]:
        work = run/label
        work.mkdir()
        (work/'transactions.csv').write_text('id|amount\na|3\nb|7\n')
        target = 'import.json'
        content = dump(dict(delimiter=delimiter))
        (work/target).write_text(content)
        task = Task('ws','cli','main',1,'import',fingerprint((work/'transactions.csv').read_text()),
                    target,'csv','字段映射','bash','import-v1',('columns','values'),
                    (sys.executable,'-I','-B','../check.py'))
        argv = (*task.runner,target,task.suite)
        proc = subprocess.run(argv,cwd=work,capture_output=True,text=True,timeout=10,check=True)
        events = [dict(kind='call',id='a',step=1,tool='write',args=dict(path=target,content=content)),
                  dict(kind='result',id='a',step=1,error=False,text='written'),
                  dict(kind='call',id='b',step=2,tool='bash',args=dict(command=shlex.join(argv))),
                  dict(kind='result',id='b',step=2,error=proc.returncode!=0,text=proc.stdout)]
        raw = dict(query='核对导入字段',trusted=True,completed=True,injections=[],events=events)
        p = dict(kind='workflow',actionRefs=['r1'],verificationRefs=['r2'],
                 operation=dict(tool='write',content=content))
        yield label,'csv','cli',[(task,raw,p)],('active' if label=='correct' else 'blocked'),(0 if label=='correct' else None)
        if label=='correct':
            spoof = deepcopy(raw)
            spoof['events'][2]['args']['command']='echo '+shlex.quote(proc.stdout)
            yield 'echo','csv','cli',[(task,spoof,p)],'blocked',None
            stale = deepcopy(raw)
            changed = dump(dict(delimiter=','))
            stale['events'][0]['args']['content']=changed
            yield 'stale','csv','cli',[(task,stale,dict(p,operation=dict(tool='write',content=changed)))],'blocked',None
