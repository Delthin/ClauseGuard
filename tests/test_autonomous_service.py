"""Current report, replay and service evidence behavior."""
import asyncio
import copy
import json
import threading
import time
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from clauseguard.config import ModelSettings, PACKAGE_ROOT
from clauseguard.reporting import write_report
from clauseguard.inputs import DEFAULT_BUNDLE
from clauseguard.server import create_app
from support import SETTINGS, complete_script, install_sdk

def fixture_report():
    return copy.deepcopy(json.loads((PACKAGE_ROOT / 'fixtures/recordings/mdn-form/report.json').read_text()))

@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setattr(ModelSettings, 'from_env', classmethod(lambda cls: SETTINGS))

def test_report_preserves_requirement_legal_scope_and_escaping(tmp_path):
    report = fixture_report(); report['findings'][0]['title'] = '<script>not markup</script>'
    report['evidence_needed'] = [{'title': 'Original excerpt', 'reason': 'Awaiting evidence', 'source_url': '', 'text': '<b>literal excerpt</b>'}]
    html = write_report(report, tmp_path)['report.html'].read_text()
    assert '&lt;script&gt;not markup&lt;/script&gt;' in html and '<script>not markup</script>' not in html
    assert 'WCAG' in html and '法律适用待确认' in html
    assert '&lt;b&gt;literal excerpt&lt;/b&gt;' in html and '<b>literal excerpt</b>' not in html
    report['standard']['requirements'][0]['source_url'] = 'javascript:invalid()'
    assert 'href="javascript:invalid()"' not in write_report(report, tmp_path)['report.html'].read_text()

def test_replay_retains_original_evidence_without_model(tmp_path, monkeypatch):
    monkeypatch.setattr(ModelSettings, 'from_env', classmethod(lambda cls: ModelSettings(model='none', api_base='https://invalid.local', api_key='')))
    source = fixture_report()
    with TestClient(create_app(tmp_path, bundle_path=DEFAULT_BUNDLE)) as client:
        config = client.get('/api/config').json(); assert config['default_case'] == 'mdn-form' and config['replay_available']
        result = client.post('/api/runs', json={'mode': 'replay'}); assert result.status_code == 202
        run_id = result.json()['id']; state = client.get('/api/runs/' + run_id).json()
        report = state['report']; assert state['status'] == 'completed' and report['agent']['mode'] == 'replay'
        assert report['agent']['recorded_mode'] == 'live' and report['generated_at'] == source['generated_at']
        for key in ('findings', 'changes', 'verification', 'collaboration', 'timeline'): assert report[key] == source[key]
        for name in ('report.html', 'report.json', 'changes.patch', 'trace.json'): assert client.get(f'/api/runs/{run_id}/artifacts/{name}').status_code == 200
    with TestClient(create_app(tmp_path, bundle_path=DEFAULT_BUNDLE)) as client: assert client.get('/api/runs/' + run_id).json()['status'] == 'completed'

def test_live_http_uses_actual_tools_and_host_state(tmp_path, configured, monkeypatch):
    state, script = complete_script(); runner = install_sdk(monkeypatch, script)
    with TestClient(create_app(tmp_path, bundle_path=DEFAULT_BUNDLE)) as client:
        response = client.post('/api/runs', json={'mode': 'live'}); assert response.status_code == 202
        run_id = response.json()['id']; deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            run = client.get('/api/runs/' + run_id).json()
            if run['status'] in {'completed', 'failed'}: break
            time.sleep(.01)
        assert run['status'] == 'completed', run.get('error')
        assert run['report']['outcome'] == 'verified' and runner.resource_mgr.tools == {}
        assert client.get(f'/api/runs/{run_id}/artifacts/changes.patch').status_code == 200

def test_cancel_waits_for_cleanup_and_preserves_partial_exports(tmp_path, configured, monkeypatch):
    started, cleaning, finish = (threading.Event() for _ in range(3))
    async def pending(output_dir, *, bundle, on_event, settings):
        started.set()
        try: await asyncio.Event().wait()
        except asyncio.CancelledError:
            cleaning.set(); assert await asyncio.to_thread(finish.wait, 3)
            report = fixture_report(); report.update(outcome='failed'); report['agent'].update(model='synthetic-fixture', completed=False)
            write_report(report, output_dir); raise
    monkeypatch.setattr('clauseguard.server.run_audit', pending)
    with TestClient(create_app(tmp_path, bundle_path=DEFAULT_BUNDLE)) as client:
        run_id = client.post('/api/runs', json={'mode': 'live'}).json()['id']; assert started.wait(3)
        url = '/api/runs/' + run_id + '/cancel'
        try:
            assert client.post(url).status_code == 202 and cleaning.wait(3)
            assert client.post(url).status_code == 202
            assert client.post('/api/runs', json={'mode': 'live'}).status_code == 409
        finally: finish.set()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            run = client.get('/api/runs/' + run_id).json()
            if run['status'] == 'failed': break
            time.sleep(.01)
        assert run['status'] == 'failed' and not run['report']['agent']['completed']
        assert 'preview' not in run and client.post(url).status_code == 409
        assert client.get(f'/api/runs/{run_id}/artifacts/report.json').status_code == 200
