import pytest
from fastapi.testclient import TestClient
from clauseguard.config import ModelSettings
from clauseguard.server import create_app
from support import SETTINGS

def test_host_origin_guards_and_default_case(tmp_path, monkeypatch):
    monkeypatch.setattr(ModelSettings, 'from_env', classmethod(lambda cls: SETTINGS))
    with TestClient(create_app(tmp_path)) as client:
        config = client.get('/api/config').json()
        assert config['default_case'] == 'input-45cc2a8593dd4b44'
        assert {c['id'] for c in config['cases']} == {
            'input-45cc2a8593dd4b44', 'input-8590451a6b564e2d', 'input-628ce41172804b4f',
            'mdn-form', 'input-590e3b20183643fe', 'input-ef11fc8133a740df', 'input-92d48d85737149d8',
            'input-6ff1341a8f624d21', 'input-4e263c4b7cd84ba3', 'input-ea2d21eb001a4deb',
        }
        assert len(config['standard']['review_requirements']) == 1
        assert '不可逆的记账功能' in config['standard']['document']['text']
        flight = next(c for c in config['cases'] if c['id'] == 'input-8590451a6b564e2d')
        assert 'signed agreement of the passenger' in flight['standard']['document']['text']
        invoice = next(c for c in config['cases'] if c['id'] == 'input-6ff1341a8f624d21')
        assert len(invoice['standard']['review_requirements']) == 2
        assert 'BR-CO-16' in invoice['standard']['document']['text']
        patch_case = next(c for c in config['cases'] if c['id'] == 'input-590e3b20183643fe')
        assert len(patch_case['standard']['review_requirements']) == 5
        example = next(c for c in config['cases'] if c['id'] == config['default_case'])
        assert example['recorded_findings'] >= 1 and example['recorded_finding_title']
        for case in (c for c in config['cases'] if c['id'] != 'mdn-form'):
            assert case['replay_available'] and case['recorded_findings'] >= 1
            replay = client.post('/api/runs', json={'mode':'replay','case_id':case['id']})
            assert replay.status_code == 202
            result = client.get('/api/runs/' + replay.json()['id']).json()['report']
            assert result['agent']['recorded_mode'] == 'live' and result['summary']['addressed'] >= 1
            assert result['standard'] == case['standard']
        assert client.get('/api/config', headers={'Host': 'outside.example'}).status_code == 400
        assert client.post('/api/runs', json={'mode': 'live'}, headers={'Origin': 'https://outside.example'}).status_code == 403
        assert client.post('/api/runs', json={'mode': 'unsupported'}).status_code == 422
        assert client.post('/api/runs', json={'case_id': 'unknown'}).status_code == 422
        assert client.get('/api/runs/missing').status_code == 404
        assert client.post('/api/inputs/prepare', json={}, headers={'Sec-Fetch-Site': 'cross-site'}).status_code == 403

def test_secret_redaction_excludes_all_credential_values():
    settings = ModelSettings(model='test', api_base='https://invalid.local', api_key='private-key-value', headers={'x-extra': 'private-header-value'})
    assert settings.redact('private-key-value private-header-value') == '[REDACTED] [REDACTED]'

def test_corrupt_saved_input_does_not_remove_its_readonly_history(tmp_path):
    import copy, json
    from uuid import uuid4
    from clauseguard.config import PACKAGE_ROOT
    from clauseguard.preparation import prepare_input
    from support import PAGE
    original=json.loads((PACKAGE_ROOT/'fixtures/recordings/mdn-form/report.json').read_text())
    from clauseguard.inputs import DEFAULT_BUNDLE,load_bundle
    base=load_bundle(DEFAULT_BUNDLE)
    bundle,_=prepare_input({'files':[{'path':PAGE,'content':(base['root']/PAGE).read_text()}]},tmp_path/'_inputs')
    identity=uuid4().hex;directory=tmp_path/identity;directory.mkdir()
    report=copy.deepcopy(original);report['case_id']=bundle['case']['id'];report['repository']=bundle['repository']
    report['agent']['model']='synthetic-restoration-only'
    (directory/'report.json').write_text(json.dumps(report))
    (directory/'state.json').write_text(json.dumps({'id':identity,'case_id':bundle['case']['id'],'mode':'live','status':'completed','created_at':'2026-01-01T00:00:00+00:00','events':[]}))
    page=bundle['root']/PAGE;page.write_text(page.read_text()+'<!-- changed saved snapshot -->')
    with TestClient(create_app(tmp_path)) as client:
        cfg=client.get('/api/config').json()
        selected=next(c for c in cfg['cases'] if c['id']==bundle['case']['id'])
        assert selected['input_available'] is False and selected['replay_available'] is True
        assert client.get('/api/runs/'+identity).json()['report']['case_id']==bundle['case']['id']
        assert client.post('/api/runs',json={'mode':'live','case_id':bundle['case']['id']}).status_code==409
        assert client.post('/api/runs',json={'mode':'replay','case_id':bundle['case']['id']}).status_code==202

def test_corrupt_state_and_report_are_isolated_without_changing_original_files(tmp_path):
    import json
    from uuid import uuid4
    broken=tmp_path/uuid4().hex;broken.mkdir();(broken/'state.json').write_text('[]')
    with TestClient(create_app(tmp_path)) as client:
        cfg=client.get('/api/config').json();assert cfg['input_notices'][0]['kind']=='run'
        identity=client.post('/api/runs',json={'mode':'replay'}).json()['id']
    report=tmp_path/identity/'report.json';report.write_text('[]')
    with TestClient(create_app(tmp_path)) as client:
        restored=client.get('/api/runs/'+identity).json()
        assert restored['status']=='completed' and restored['recovery_error'] and 'report' not in restored
        assert client.get('/api/runs/'+identity+'/artifacts/report.json').status_code==409
        assert client.get('/api/runs/'+identity+'/artifacts/report.html').status_code==200
        assert client.get('/api/config').status_code==200
    assert report.read_text()=='[]' and (broken/'state.json').read_text()=='[]'
