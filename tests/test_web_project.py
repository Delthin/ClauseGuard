"""One browser-backed project flow: real DOM, original tests, clauses and anti-deletion."""
from pathlib import Path
import json
from fastapi.testclient import TestClient
from clauseguard.server import create_app
from clauseguard.reporting import write_report
import pytest
from clauseguard.browser import browser_status
from clauseguard.projects import prepare_repository
from clauseguard.autonomous import AutonomousWorkspace
from test_projects import repository

@pytest.mark.skipif(not browser_status()['available'],reason='Native isolated Edge requires macOS')
def test_browser_project_preserves_behavior_and_runs_original_tests(tmp_path):
    root=repository(tmp_path)
    before='<!doctype html><html lang="en"><head><title>Customer support</title></head><body><main><img src="data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22/%3E"><button type="button"></button><form action="/support" method="post"><span>Email</span><input name="email" required><button type="submit">Send</button></form></main></body></html>'
    (root/'index.html').write_text(before)
    project,bundle,review=prepare_repository({'path':str(root),'rule_ids':['document-title','image-alt','button-name','label'],
        'project_test_command':'node --test test_site.mjs','requirements_document':{'title':'Support requirements','version':'2026-11','text':'# Contact behavior\nKeep email submission and the support endpoint.'}},tmp_path/'inputs',tmp_path/'projects')
    engine=AutonomousWorkspace(bundle['case']['id'],tmp_path/'run',bundle=bundle);engine.prepare()
    assert {c['rule_id'] for c in engine._before['checks'] if c['status']=='fail'}=={'image-alt','button-name','label'}
    assert 'ip_network_denied' in engine._before['browser']['sandbox']['verified']
    with pytest.raises(ValueError,match='actual failed host browser rule'):
        engine.record_finding({'requirement_id':'document-title','title':'invented issue','severity':'high','file':'index.html','line_start':1,'line_end':1,'explanation':'not observed','remediation':'none'})
    for rule in ('image-alt','button-name','label'):
        engine.record_finding({'requirement_id':rule,'title':rule,'severity':'high','file':'index.html','line_start':1,'line_end':1,'explanation':'Observed actual browser failure','remediation':'Add accessible description without changing behavior'})
    evidence=engine.record_clause_assessment('DOC-001','applicable','The original form posts email to the support endpoint.',[{'file':'index.html','line_start':1,'line_end':1}],[])
    assert evidence['sources'][0]['source_sha256']==bundle['files']['index.html']
    with pytest.raises(ValueError):engine.write_file('test_site.mjs','disabled')
    fixed=before.replace('<img ','<img alt="" ').replace('<button type="button">','<button type="button" aria-label="Open support">').replace('<input name="email"','<input aria-label="Email" name="email"')
    engine.write_file('index.html',fixed)
    for identity in ('CG-001','CG-002','CG-003'): engine.record_disposition(identity, 'addressed', 'Accessible descriptions in original controls.', ['index.html'])
    command=engine.run_command(['--test','test_site.mjs'],runtime='node');assert command['returncode']==0 and '# tests 1' in command['stdout']
    verification=engine.finalize();assert verification['status']=='passed',verification
    assert verification['final_regression']['project_command']['returncode']==0
    report=engine.build_report();assert report['outcome']=='verified' and len(report['clause_assessments'])==1
    output=tmp_path/'http';identity='a'*32;directory=output/identity;directory.mkdir(parents=True)
    report['agent']={'mode':'live','completed':True,'model':'synthetic-no-network'};write_report(report,directory)
    (directory/'state.json').write_text(json.dumps({'id':identity,'case_id':bundle['case']['id'],'mode':'live','status':'completed','events':[],'created_at':report['generated_at']}))
    with TestClient(create_app(output)) as client:
        response=client.post('/api/runs/'+identity+'/clauses/DOC-001',json={'confirmed':True,'document_sha256':report['standard']['document']['sha256'],'decision':'accept_observation','reason':'Original form names and endpoint verified against source.'})
        assert response.status_code==200,response.text
        assert client.get('/api/runs/'+identity+'/clauses').json()['decisions']['DOC-001']['decision']=='accept_observation'
        exported=client.get('/api/runs/'+identity+'/reviewed/report.html');assert exported.status_code==200 and 'Original form names and endpoint verified' in exported.text
        assert 'human_decisions' not in json.loads((directory/'report.json').read_text())
    engine.write_file('test_added.mjs','import test from "node:test"; test.skip("not executed",()=>{});')
    engine.write_file('index.html',fixed.replace('<button type="submit">Send</button>',''))
    final=engine.finalize();assert final['status']=='failed'
    assert final['final_regression']['status']=='failed' and 'test_added.mjs' in final['final_regression']['project_command']['arguments']
    assert (root/'index.html').read_text()==before


@pytest.mark.skipif(not browser_status()['available'], reason='Native isolated Edge requires macOS')
def test_browser_handoff_keeps_thirteenth_failure(tmp_path):
    from clauseguard.collaboration import Collaboration
    root = repository(tmp_path)
    buttons = ''.join(f'<button id="b{i}"></button>' for i in range(13))
    (root / 'index.html').write_text('<!doctype html><html lang=en><title>Buttons</title><main>' + buttons + '</main></html>')
    _, bundle, _ = prepare_repository({'path':str(root), 'rule_ids':['button-name']}, tmp_path/'inputs', tmp_path/'projects')
    engine = AutonomousWorkspace(bundle['case']['id'], tmp_path/'run', bundle=bundle); engine.prepare()
    team = Collaboration(engine); team.begin('inspector', 1)
    offset = 0; nodes = []
    while True:
        page = team.invoke('inspector', 'read_evidence', {'section':'browser', 'offset':offset})
        nodes.extend(item['node'] for item in page['browser'] if item.get('rule_id') == 'button-name')
        offset = page['next_offset']
        if offset is None: break
        assert 'browser' not in team.evidence_reads
    assert len(nodes) == 13 and len({tuple(n['target']) for n in nodes}) == 13
    assert 'browser' in team.evidence_reads
