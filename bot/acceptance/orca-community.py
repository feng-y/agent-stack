import json,re,subprocess,tempfile,sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
if len(sys.argv) < 2:
    raise SystemExit('usage: python3 bot/acceptance/orca-community.py PSTACK_CHECKOUT [CASE ...]')
src=Path(sys.argv[1]).resolve()
cli=Path(__file__).resolve().parents[1]/'dist'/'cli.js'
def git(obj):
    return subprocess.check_output(['git','-C',str(src),'show',obj])
rev=subprocess.check_output(['git','-C',str(src),'rev-parse','HEAD'],text=True).strip()
assert rev=='807086a07d63d87a13051a4a382e380f6e8b4485'
def task(name,root):
    home=root/name
    home.mkdir()
    srcpath=f'bots/{name}'
    meta=git(f'HEAD:{srcpath}/template.json')
    spec=json.loads(meta)
    (home/'template.json').write_bytes(meta)
    paths=subprocess.check_output(['git','-C',str(src),'ls-tree','-r','--name-only','HEAD',srcpath],text=True).splitlines()
    files=[p for p in paths if p.endswith('.md')]
    for p in files:
        dest=home/p.removeprefix(srcpath+'/')
        dest.parent.mkdir(parents=True,exist_ok=True)
        dest.write_bytes(git('HEAD:'+p))
    state=home/'db'
    def call(*args,fail=None):
        p=subprocess.run(['node',str(cli),str(state),*map(str,args)],capture_output=True,text=True,timeout=155)
        if fail:
            assert p.returncode != 0 and fail in p.stderr, (p.returncode,p.stderr)
            return
        assert p.returncode==0,p.stderr
        return json.loads(p.stdout)
    raw=str(home/'template.json')
    plan=call('inspect',raw,home)
    assert plan['format']=='pstack-template'
    ins=call('install',raw,home)
    assert ins['version']==plan['version']
    bot=ins['botId']
    assert bot==plan['botId']
    assert call('install',raw,home)['duplicate']
    assert (home/'template.json').read_bytes()==meta
    bundle=call('export',bot)['bundle']
    assert bundle['bot']['name']==spec['name']
    for f in ['SOUL.md','MEMORY.md']:
        assert bundle['files'][f].encode()==git(f'HEAD:{srcpath}/{f}')
    for f in files:
        rel=f.removeprefix(srcpath+'/')
        if rel.startswith('memory/'): assert bundle['files'][rel].encode()==git('HEAD:'+f)
    assert 'source' in ins['needsReview']
    assert {'skill:'+skill for skill in spec['skills']} <= set(ins['dependencies']['required'])
    assert {a['name'] for a in spec['automations']}==set(ins['dependencies']['inactiveAutomations'])
    call('send',bot,'case','e1','disabled probe',fail='bot_paused')
    if name in ['benny','engineering-lead']:
        assert spec['skills']
        call('enable',bot,fail='bot_dependencies_missing')
        assert call('export',bot)['bundle']['bot']['paused']
        call('status',bot,'case','e1',fail='bot_work_not_found')
        print(f"{name} DIRECT_IMPORT_OK; enable blocked on dependencies; "
            f"skills={len(spec['skills'])} inactive_automations={len(spec['automations'])}",flush=True)
        return
    call('enable',bot)
    if name=='jobs':
        prompt='Synthetic product: a 4th grader’s offline vocabulary notebook. There are already 12 settings pages and kids abandon their first review. Suggest 1 to 3 features with one-line rationale and explicitly label what to cut as Cut. Text only; do not use tools, create files or contact anyone.'
        call('send',bot,'case','e1',prompt)
        assert call('send',bot,'case','e1',prompt)['duplicate']
        assert call('drain',bot,'case')['runs']==1
        a=call('status',bot,'case','e1')
        reply=a['reply']['text']
        assert a['event']['state']=='done' and a['thread']
        assert re.search(r'\bcut\b',reply,re.I) and re.search(r'review|vocab|word',reply,re.I),reply
        print(name,'REAL_CODEX_OK',json.dumps(reply,ensure_ascii=False),flush=True)
    else:
        prompt='Synthetic scenario: my construction shop is behind on receipts and next week’s crew schedule. What should I do? For this test I omitted the shop identity, crew size and existing tools. Text only; ask for what your role requires. Do not use tools, contact people or write files.'
        call('send',bot,'case','e1',prompt)
        assert call('drain',bot,'case')['runs']==1
        a=call('status',bot,'case','e1')
        assert a['event']['state']=='deferred' and a['thread'] and a['waits'][0]['id'],a
        q=a['waits'][0]['question']
        assert re.search(r'company|shop|business',q,re.I) and re.search(r'crew|size|people',q,re.I) and re.search(r'tool|spreadsheet|QuickBooks|what.{0,40}(use|using)|how.{0,40}(track|schedule)',q,re.I),q
        answer='Fictional shop Cedar Bench, four people, existing spreadsheet. Give two or three concrete actions for receipts and scheduling; do not invent money or send anything.'
        event=call('answer',bot,'case',a['waits'][0]['id'],answer)['eventId']
        assert call('answer',bot,'case',a['waits'][0]['id'],answer)['eventId']==event
        assert call('drain',bot,'case')['runs']==1
        b=call('status',bot,'case',event)
        assert b['thread']==a['thread'] and b['version']==a['version'] and b['event']['state']=='done',b
        assert call('status',bot,'case','e1')['waits'][0]['state']=='consumed'
        reply=b['reply']['text']
        assert re.search(r'receipt',reply,re.I) and re.search(r'schedul|calendar|crew',reply,re.I),reply
        print(name,'REAL_CODEX_WAIT_RESUME_OK',json.dumps(dict(question=q,reply=reply),ensure_ascii=False),flush=True)
with tempfile.TemporaryDirectory(prefix='orca-community-acceptance-') as temp:
    with ThreadPoolExecutor(max_workers=4) as pool:
        for fut in [pool.submit(task,n,Path(temp)) for n in (tuple(sys.argv[2:]) or ('jobs','foreman','engineering-lead','benny'))]:
            fut.result()
