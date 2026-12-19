"""Input selection, confirmation and restart persistence; no model calls."""
import copy
import hashlib
import json
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from clauseguard.config import ModelSettings
from clauseguard.inputs import DEFAULT_BUNDLE, load_bundle
from clauseguard.preparation import prepare_input, bundle_digest
from clauseguard.server import create_app
from support import SETTINGS, PAGE

def payload():
    base = load_bundle(DEFAULT_BUNDLE)
    return {'name': 'Selected form', 'files': [{'path': PAGE, 'content': (base['root'] / PAGE).read_text()}],
            'legal_preset': 'eu-public-web', 'scenario': 'A public-sector website scenario requiring contextual review.'}

def test_automatic_snapshot_and_scope_classification(tmp_path):
    data = payload(); data.update(source_url='https://www.w3.org/TR/WCAG21/#contrast-minimum', clause_text='Further rendering evidence is needed.')
    bundle, review = prepare_input(data, tmp_path / 'inputs')
    assert bundle['repository']['kind'] == 'local_snapshot' and bundle['repository']['commit'] is None
    assert bundle['repository']['version'].startswith('sha256:')
    assert bundle['verification']['targets'][PAGE] == {'name': 'Enter your name:', 'age': 'Enter your age:'}
    plan = bundle['standard']['assessment_plan']
    assert [v['id'] for v in plan['automatic']] == ['1.3.1']
    assert {v['classification'] for v in plan['needs_evidence']} == {'context_required', 'evidence_required'}
    assert not review['confirmed'] and review['digest'] == bundle_digest(bundle)

@pytest.mark.parametrize('change', ['path', 'duplicate', 'large', 'type', 'source', 'too-many-controls', 'missing-caption'])
def test_invalid_upload_is_rejected_before_persistence(tmp_path, change):
    data = payload()
    if change == 'path': data['files'][0]['path'] = '../outside.html'
    elif change == 'duplicate': data['files'].append(copy.deepcopy(data['files'][0]))
    elif change == 'large': data['files'][0]['content'] = 'x' * (128 * 1024 + 1)
    elif change == 'type': data['files'][0]['path'] = 'program.py'
    elif change == 'source': data['source_url'] = 'https://:443'
    elif change == 'too-many-controls': data['files'][0]['content'] = '<form>' + ''.join(f'<p>Field {i}</p><input name="field_{i}">' for i in range(33)) + '</form>'
    else: data['files'][0]['content'] = '<form><input name="field"></form>'
    with pytest.raises(ValueError): prepare_input(data, tmp_path / 'inputs')
    assert not (tmp_path / 'inputs').exists()

def test_confirm_before_run_and_restore_on_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(ModelSettings, 'from_env', classmethod(lambda cls: SETTINGS))
    with TestClient(create_app(tmp_path)) as client:
        result = client.post('/api/inputs/prepare', json=payload()); assert result.status_code == 201
        preview = result.json(); identity = preview['id']
        assert client.post(f'/api/inputs/{identity}/confirm', content=' ' * 4097).status_code == 413
        assert client.post('/api/runs', json={'mode': 'live', 'case_id': identity}).status_code == 409
        assert client.post(f'/api/inputs/{identity}/confirm', json={'confirmed': True, 'digest': 'wrong'}).status_code == 409
        assert client.post(f'/api/inputs/{identity}/confirm', json={'confirmed': False, 'digest': preview['digest']}).status_code == 409
        confirmed = client.post(f'/api/inputs/{identity}/confirm', json={'confirmed': True, 'digest': preview['digest']})
        assert confirmed.status_code == 200 and confirmed.json()['confirmed'] is True
    with TestClient(create_app(tmp_path)) as client:
        case = next(c for c in client.get('/api/config').json()['cases'] if c['id'] == identity)
        assert case['confirmed'] is True and case['prepared'] is True
        assert client.get(f'/api/inputs/{identity}').json()['digest'] == preview['digest']
        editable = client.get(f'/api/inputs/{identity}/edit').json()
        assert editable['files'] == payload()['files'] and editable['scenario'] == payload()['scenario']
        assert editable['legal_preset'] == 'eu-public-web'
        path = tmp_path / '_inputs' / identity / 'source' / PAGE
        original = path.read_text(); path.write_text(original + 'changed')
        assert client.post('/api/runs', json={'mode': 'live', 'case_id': identity}).status_code == 409

def test_pdf_preview_keeps_official_columns_separate(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        original = client.get("/samples/CELEX-32004R0261-EN.pdf")
        preview = client.post("/api/documents/pdf", content=original.content)
        assert preview.status_code == 200
        pages = preview.json()["pages"]
        assert len(pages) == 7
        article, rest = pages[4].split("\nArticle 8\n", 1)
        assert "by four hours" in article and "signed agreement of the passenger" in article
        assert "Right to reimbursement" in rest and "Right to reimbursement" not in article
        assert client.post("/api/documents/pdf", content=b"%PDF-invalid").status_code == 422
        assert client.get("/api/runs").json() == []

def test_source_snapshot_edit_preserves_configured_project_test(tmp_path):
    command = {'runtime':'python','arguments':['-m','unittest','discover','-v']}
    data = {'name':'Configured source', 'profile':'source-review', 'project_test':command,
        'files':[{'path':'app.py','content':'value = 1'}, {'path':'test_app.py','content':'import unittest'}],
        'requirements_document':{'title':'Project requirements','version':'1','text':'# Values\nPreserve the public value.'}}
    with TestClient(create_app(tmp_path)) as client:
        prepared = client.post('/api/inputs/prepare', json=data)
        assert prepared.status_code == 201
        editable = client.get('/api/inputs/' + prepared.json()['id'] + '/edit').json()
        assert editable['project_test'] == command and editable['files'] == data['files']
        restored = client.post('/api/inputs/prepare', json=editable)
        assert restored.status_code == 201 and restored.json()['project_test'] == command


@pytest.mark.parametrize('source', ['', 'https://www.w3.org/TR/2018/REC-WCAG21-20180605/#info-and-relationships'])
def test_user_excerpt_is_retained_without_silently_replacing_technical_clause(tmp_path, source):
    data = payload(); data.update(source_url=source, clause_text='User supplied excerpt awaiting verification.')
    bundle, _ = prepare_input(data, tmp_path / 'inputs')
    pending = bundle['standard']['evidence_needed'][-1]
    assert pending['text'] == data['clause_text'] and pending['source_url'] == source
    assert pending['classification'] == 'evidence_required'
    assert bundle['standard']['requirements'][0]['id'] == '1.3.1'
    assert bundle['standard']['requirements'][0]['text'] != data['clause_text']

def test_layout_inference_is_not_bound_to_example_field_names(tmp_path):
    html = '<form action="/contact" method="post"><fieldset><legend>Contact</legend><div><span>Your email:</span><input type="email" name="contact_email"></div><div><span>Your message:</span><textarea name="message"></textarea></div><button type="submit">Send</button></fieldset></form>'
    bundle, _ = prepare_input({'files': [{'path': 'ui/screens/feedback/index.htm', 'content': html}]}, tmp_path / 'inputs')
    assert bundle['verification']['targets']['ui/screens/feedback/index.htm'] == {'contact_email': 'Your email:', 'message': 'Your message:'}

def test_hidden_text_is_not_inferred_as_a_visible_prompt(tmp_path):
    data = {'files': [{'path': 'hidden.html', 'content': '<form><label hidden for="item">Hidden prompt</label><input id="item" name="item"></form>'}]}
    with pytest.raises(ValueError, match='原有可见提示'):
        prepare_input(data, tmp_path / 'inputs')

def test_cli_registered_bundle_is_not_mistaken_for_managed_input(tmp_path):
    bundle, _ = prepare_input(payload(), tmp_path / 'generated')
    path = tmp_path / 'generated' / bundle['case']['id'] / 'bundle.json'
    with TestClient(create_app(tmp_path / 'different-output', bundle_path=path)) as client:
        case = next(c for c in client.get('/api/config').json()['cases'] if c['id'] == bundle['case']['id'])
        assert case['confirmed'] is True and case['prepared'] is False

def test_preparation_rejects_bad_json_and_cross_site(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        assert client.post('/api/inputs/prepare', content='not json').status_code == 422
        assert client.post('/api/inputs/prepare', json=payload(), headers={'Origin': 'https://outside.example'}).status_code == 403

@pytest.mark.parametrize('damage', ['source', 'manifest', 'standard', 'review-missing', 'review-malformed'])
def test_restart_isolates_damage_without_modifying_saved_input(tmp_path, damage):
    root = tmp_path / 'runs'
    store = root / '_inputs'
    broken, _ = prepare_input(payload(), store)
    healthy, _ = prepare_input(payload(), store)
    directory = store / broken['case']['id']
    if damage == 'source':
        path = broken['root'] / PAGE; path.write_text(path.read_text() + '<!-- changed -->')
    elif damage == 'manifest':
        path = directory / 'bundle.json'; path.write_text('[]')
    elif damage == 'standard':
        path = directory / 'requirements.json'; path.write_text('[]')
    elif damage == 'review-missing':
        path = directory / 'review.json'; path.unlink()
    else:
        path = directory / 'review.json'; path.write_text('{interrupted')
    saved = path.read_bytes() if path.exists() else None
    with TestClient(create_app(root)) as client:
        cfg = client.get('/api/config').json()
        assert any(c['id'] == healthy['case']['id'] for c in cfg['cases'])
        notice = next(n for n in cfg['input_notices'] if n['id'] == broken['case']['id'])
        assert notice['name'] == (broken['case']['id'] if damage == 'manifest' else broken['case']['name'])
        if damage.startswith('review'):
            selected = next(c for c in cfg['cases'] if c['id'] == broken['case']['id'])
            assert not selected['confirmed'] and notice['can_confirm']
            preview = client.get('/api/inputs/' + broken['case']['id']).json()
            assert client.post('/api/inputs/' + broken['case']['id'] + '/confirm', json={'confirmed':True,'digest':preview['digest']}).status_code == 200
            assert not any(n['id'] == broken['case']['id'] for n in client.get('/api/config').json()['input_notices'])
        else:
            assert all(c['id'] != broken['case']['id'] for c in cfg['cases'])
            assert not notice['can_confirm']
    if not damage.startswith('review'):
        assert path.read_bytes() == saved

def test_interrupted_preparation_never_registers_a_partial_snapshot(tmp_path, monkeypatch):
    import clauseguard.preparation as preparation
    def fail_review(*args): raise OSError('simulated interrupted persistence')
    monkeypatch.setattr(preparation, 'save_review', fail_review)
    with pytest.raises(OSError): prepare_input(payload(), tmp_path / '_inputs')
    assert list((tmp_path / '_inputs').iterdir()) == []
    pending = tmp_path / '_inputs' / '_pending-interrupted'
    pending.mkdir()
    with TestClient(create_app(tmp_path)) as client:
        cfg = client.get('/api/config').json()
        assert not any(case['prepared'] for case in cfg['cases'])
        assert cfg['input_notices'][0]['id'] == pending.name
    assert pending.exists()
