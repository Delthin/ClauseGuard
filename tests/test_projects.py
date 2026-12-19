"""Real local Git input and explicit adoption; no model requests."""
import copy
import json
from pathlib import Path
import subprocess
import pytest
from fastapi.testclient import TestClient
from clauseguard.inputs import DEFAULT_BUNDLE,load_bundle
from clauseguard.projects import prepare_repository,adoption_preview,adopt,revert_adoption,load_projects,sha
from clauseguard.server import create_app

def repository(tmp_path):
    root=tmp_path/'repository';root.mkdir()
    subprocess.run(['/usr/bin/git','init','-q',str(root)],check=True)
    base=load_bundle(DEFAULT_BUNDLE);page=next(iter(base['verification']['targets']))
    (root/'index.html').write_text((base['root']/page).read_text())
    (root/'site.js').write_text('export const version = 1;\n')
    (root/'test_site.mjs').write_text("import test from 'node:test'; import assert from 'node:assert/strict'; test('existing behavior',()=>assert.equal(1,1));\n")
    (root/'.env').write_text('PRIVATE_KEY=must-not-copy\n')
    subprocess.run(['/usr/bin/git','-C',str(root),'add','.'],check=True)
    subprocess.run(['/usr/bin/git','-C',str(root),'-c','user.name=Test','-c','user.email=test@example.invalid','commit','-qm','baseline'],check=True)
    return root

def prepared(tmp_path):
    root=repository(tmp_path);project,bundle,review=prepare_repository({'path':str(root),'project_test':{'runtime':'node','arguments':['--test','test_site.mjs']}},tmp_path/'inputs',tmp_path/'projects')
    return root,project,bundle,review

def result(project,bundle,tmp_path):
    run=tmp_path/'run';workspace=run/'workspace';workspace.mkdir(parents=True)
    changes=[]
    for name in ('index.html','site.js'):
        before=(bundle['root']/name).read_bytes();after=before+b'\n'
        (workspace/name).write_bytes(after)
        changes.append({'file':name,'before_sha256':sha(before),'after_sha256':sha(after),'patch':'synthetic adoption fixture'})
    return run,{'outcome':'verified','case_id':bundle['case']['id'],'repository':{**bundle['repository'],'baseline_sha256':bundle['files']},'agent':{'mode':'live','completed':True,'model':'synthetic-no-network'},'changes':changes}

def test_repository_selection_keeps_git_version_context_and_original_tests(tmp_path):
    root,project,bundle,review=prepared(tmp_path)
    assert bundle['repository']['git_commit'] and not bundle['repository']['git_dirty']
    assert bundle['repository']['project_id']==project['id'] and not review['confirmed']
    assert 'site.js' in bundle['files'] and '.env' not in bundle['files']
    assert bundle['protected_tests']==['test_site.mjs']
    assert bundle['verification']['project_test']=={'runtime':'node','arguments':['--test','test_site.mjs']}
    assert list(load_projects(tmp_path/'projects'))[0]['root']==str(root)
    assert any(v['path']=='.env' for v in project['excluded'])

def test_adoption_is_explicit_version_bound_and_reversible(tmp_path,monkeypatch):
    root,project,bundle,_=prepared(tmp_path);run,report=result(project,bundle,tmp_path)
    before=(root/'index.html').read_bytes();preview=adoption_preview(project,report,run)
    with pytest.raises(ValueError):adopt(project,report,run,digest=preview['digest'],selected=['index.html'],confirmed=False)
    assert adopt(project,report,run,digest=preview['digest'],selected=['index.html','site.js'],confirmed=True)['status']=='applied'
    assert (root/'index.html').read_bytes()==before+b'\n'
    assert (root/'.env').read_text()=='PRIVATE_KEY=must-not-copy\n'
    original=Path.replace
    with monkeypatch.context() as context:
        def fail_middle(path,target):
            if Path(target)==root/"site.js":raise OSError("simulated reversal failure")
            return original(path,target)
        context.setattr(Path,"replace",fail_middle)
        with pytest.raises(OSError):revert_adoption(project,run,True)
    assert all(sha((root/c["file"]).read_bytes())==c["after_sha256"] for c in report["changes"])
    assert revert_adoption(project,run,True)["status"]=="reverted"
    assert (root/'index.html').read_bytes()==before

def test_source_changes_block_adoption_and_newer_edits_block_revert(tmp_path):
    root,project,bundle,_=prepared(tmp_path);run,report=result(project,bundle,tmp_path)
    preview=adoption_preview(project,report,run);adopt(project,report,run,digest=preview['digest'],selected=['index.html','site.js'],confirmed=True)
    (root/'index.html').write_text('new user edit')
    with pytest.raises(ValueError,match='不能自动回退'):revert_adoption(project,run,True)
    assert (root/'index.html').read_text()=='new user edit'
    with pytest.raises(ValueError,match='原仓库已变化'):adoption_preview(project,report,run)

def test_partial_write_failure_rolls_back_only_our_writes(tmp_path,monkeypatch):
    root,project,bundle,_=prepared(tmp_path);run,report=result(project,bundle,tmp_path)
    preview=adoption_preview(project,report,run);original=Path.replace
    def replace(path,target):
        if Path(target)==root/'site.js':raise OSError('simulated write failure')
        return original(path,target)
    monkeypatch.setattr(Path,'replace',replace)
    with pytest.raises(OSError):adopt(project,report,run,digest=preview['digest'],selected=['index.html','site.js'],confirmed=True)
    assert (root/'index.html').read_bytes()==(bundle['root']/'index.html').read_bytes()
    assert json.loads((run/'adoption.json').read_text())['status']=='rolled_back'

def test_project_http_preparation_refresh_and_history_survive_restart(tmp_path):
    root=repository(tmp_path);output=tmp_path/'outputs'
    with TestClient(create_app(output)) as client:
        response=client.post('/api/projects',json={'path':str(root),'name':'My real project'})
        assert response.status_code==201,response.text
        data=response.json();identity=data['project']['id'];case=data['id']
        assert data['project']['root']==str(root) and not data['confirmed']
        assert client.post('/api/inputs/'+case+'/confirm',json={'confirmed':True,'digest':data['digest']}).status_code==200
        (root/'site.js').write_text('export const version = 2;')
        updated=client.post('/api/projects/'+identity+'/refresh',json={}).json()
        assert updated['id']!=case and updated['project']['id']==identity
        assert client.get('/api/runs',params={'project_id':identity}).json()==[]
    with TestClient(create_app(output)) as client:
        project=client.get('/api/projects').json()[0]
        assert project['id']==identity and project['case_id']==updated['id']


@pytest.mark.parametrize('operation', ['adopt', 'revert'])
def test_process_exit_recovery_preserves_later_edits(tmp_path, operation):
    import sys
    from clauseguard.projects import recovery_preview, recover_adoption
    root, project, bundle, _ = prepared(tmp_path)
    run, report = result(project, bundle, tmp_path)
    preview = adoption_preview(project, report, run)
    if operation == 'revert':
        adopt(project, report, run, digest=preview['digest'], selected=['index.html','site.js'], confirmed=True)
    data = tmp_path / 'recovery-input.json'
    data.write_text(json.dumps({'project':project, 'report':report, 'run':str(run), 'digest':preview['digest']}))
    script = chr(10).join([
        'import json,os,sys', 'from pathlib import Path', 'import clauseguard.projects as p',
        'data=json.loads(Path(sys.argv[1]).read_text())', 'original=p._replace_bytes',
        'def interrupted(*args):', '    original(*args)', '    os._exit(73)',
        'p._replace_bytes=interrupted',
        'if sys.argv[2]=="adopt":p.adopt(data["project"],data["report"],Path(data["run"]),digest=data["digest"],selected=["index.html","site.js"],confirmed=True)',
        'else:p.revert_adoption(data["project"],Path(data["run"]),True)'])
    assert subprocess.run([sys.executable, '-c', script, str(data), operation]).returncode == 73
    state = recovery_preview(project, run)
    assert {f['state'] for f in state['recovery']['files']} == {'before', 'after'}
    (root/'site.js').write_text('later user edit')
    state = recovery_preview(project, run)
    recovered = recover_adoption(project, run, digest=state['recovery']['digest'], confirmed=True)
    assert recovered['status'] == 'recovery_required'
    assert (root/'site.js').read_text() == 'later user edit'
    assert (root/'index.html').read_bytes() == (bundle['root']/'index.html').read_bytes()
    (root/'site.js').write_bytes((bundle['root']/'site.js').read_bytes())
    state = recovery_preview(project, run)
    assert recover_adoption(project, run, digest=state['recovery']['digest'], confirmed=True)['status'] == 'reverted'


def test_history_keeps_duplicate_positions_and_tracks_insertions(tmp_path):
    from clauseguard.projects import compare_runs
    old_root = tmp_path/'old'; new_root = tmp_path/'new'; old_root.mkdir(); new_root.mkdir()
    before = 'log(secret)\nlog(secret)\n'; after = '# comment\n' + before
    (old_root/'main.py').write_text(before); (new_root/'main.py').write_text(after)
    old_bundle = {'root':old_root, 'files':{'main.py':sha(before.encode())}}
    new_bundle = {'root':new_root, 'files':{'main.py':sha(after.encode())}}
    previous = {'case_id':'old', 'input_profile':'source-review', 'outcome':'reviewed',
        'repository':{'reviewed_paths':['main.py']}, 'standard':{'review_requirements':[{'id':'DOC-001','text':'No secret logs'}]},
        'findings':[{'id':f'CG-{n}', 'requirement_id':'DOC-001', 'file':'main.py', 'line_start':n, 'line_end':n,
            'title':'Secret log', 'evidence':{'snippet':'log(secret)'}} for n in (1,2)]}
    current = copy.deepcopy(previous)
    for f in current['findings']: f['line_start'] += 1; f['line_end'] += 1
    matched = compare_runs(current, previous, current_bundle=new_bundle, previous_bundle=old_bundle)
    assert len(matched['continuing']) == 2 and len({f['key'] for f in matched['continuing']}) == 2
    assert not matched['new'] and not matched['no_longer_observed']
    uncertain = compare_runs(current, previous)
    assert len(uncertain['uncompared_previous']) == 2 and not uncertain['no_longer_observed']
    current['findings'].pop()
    remaining = compare_runs(current, previous, current_bundle=new_bundle, previous_bundle=old_bundle)
    assert len(remaining['continuing']) == 1 and len(remaining['no_longer_observed']) == 1
    reduced = '# comment\nlog(secret)\n'
    (new_root/'main.py').write_text(reduced); new_bundle['files']['main.py'] = sha(reduced.encode())
    ambiguous = compare_runs(current, previous, current_bundle=new_bundle, previous_bundle=old_bundle)
    assert len(ambiguous['uncompared_previous']) == 2 and not ambiguous['no_longer_observed']
    assert len(ambiguous['uncompared_current']) == 1 and not ambiguous['continuing']
