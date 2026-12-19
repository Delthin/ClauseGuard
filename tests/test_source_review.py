"""Source-only reviews never execute a repository or claim automatic compliance."""
import copy
import json
import subprocess

import pytest
from fastapi.testclient import TestClient
from clauseguard.autonomous import AutonomousWorkspace
from clauseguard.collaboration import Collaboration
from clauseguard_evidence import bind_approval, check_approval
from clauseguard.projects import prepare_repository, compare_runs
from clauseguard.reporting import write_report
from clauseguard.server import create_app


def read_all(team, role, tool, **arguments):
    offset = 1 if tool in {'read_file', 'read_baseline'} else 0
    while True:
        result = team.invoke(role, tool, {**arguments, 'offset': offset})
        assert not result.get('error')
        offset = result.get('next_offset')
        if offset is None:
            break


def test_source_review_adoption_refresh_and_human_record_without_execution(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('Source-only review attempted sandbox execution')
    monkeypatch.setattr('clauseguard.autonomous.SeatbeltSandbox', forbidden)
    root = tmp_path / 'project'; root.mkdir()
    (root / 'handler.go').write_text('package main\nfunc login(password string) { println(password) }\n')
    (root / 'service.toml').write_text('[service]\nport = 8080\n')
    subprocess.run(['git', 'init', '-q', str(root)], check=True)
    document = {'title': 'Arbitrary supplied policy', 'version': '2026', 'text': '# Password logging\nDo not log passwords.'}
    output = tmp_path / 'outputs'
    project, bundle, _ = prepare_repository({'path': str(root), 'profile': 'source-review',
        'requirements_document': document}, output / '_inputs', output / '_projects')
    assert set(bundle['files']) == {'handler.go', 'service.toml'}
    assert bundle['verification']['targets'] == {} and not bundle['standard']['requirements']
    run_id = 'a' * 32; run = output / run_id
    engine = AutonomousWorkspace(bundle['case']['id'], run, bundle=bundle); engine.prepare()
    with pytest.raises(ValueError, match='没有有依据的发现'):
        engine.write_file('tests/conftest.py', 'import pytest')
    with pytest.raises(ValueError, match='没有有依据的发现'):
        engine.replace_text('handler.go', 'println(password)', 'println("login")')
    assert not (engine.workspace / 'tests/conftest.py').exists()
    with pytest.raises(ValueError, match='静态审查'):
        engine.run_command(['-c', 'raise SystemExit(0)'])
    team = Collaboration(engine); team.begin('inspector', 1)
    for path in ('standard.json', 'handler.go', 'service.toml'):
        read_all(team, 'inspector', 'read_file', path=path)
    engine._inspected_paths = team.reads & set(bundle['files'])
    engine.record_clause_assessment('DOC-001', 'applicable', 'The handler logs the password.',
        [{'file': 'handler.go', 'line_start': 2, 'line_end': 2}], ['Deployment retention is outside this snapshot.'])
    engine.record_finding({'requirement_id': 'DOC-001', 'title': 'Password reaches logs', 'severity': 'high',
        'file': 'handler.go', 'line_start': 2, 'line_end': 2, 'explanation': 'The password is passed to println.',
        'remediation': 'Record only a constant login event.'})
    before = (root / 'handler.go').read_text()
    engine.replace_text('handler.go', 'println(password)', 'println("login")')
    engine.record_disposition('CG-001', 'addressed', 'Log only a constant event.', ['handler.go'])
    engine.finalize()
    team.begin('reviewer', 1)
    for section in ('audit', 'changes', 'verification', 'commands'):
        read_all(team, 'reviewer', 'read_evidence', section=section)
    for path in ('standard.json', 'handler.go'):
        read_all(team, 'reviewer', 'read_file', path=path)
    read_all(team, 'reviewer', 'read_baseline', path='handler.go')
    team.submit_review('approve', 'The actual diff removes password logging and preserves the handler.', [])
    report = team.decorate(engine.build_report())
    assert report['outcome'] == 'reviewed' and report['summary']['verified'] == 0
    approval = bind_approval(report, report["collaboration"]["reviews"][-1])
    assert check_approval(report, approval)["valid"]
    assert report['summary']['clauses_pending'] == report['summary']['clauses_missing_evidence'] == 1
    assert report['verification']['status'] == report['verification']['final_regression']['status'] == 'not_run'
    assert not report['commands']
    report['agent'] = {'mode': 'live', 'completed': True, 'model': 'synthetic-no-network'}
    write_report(report, run)
    (run / 'state.json').write_text(json.dumps({'id': run_id, 'case_id': bundle['case']['id'],
        'mode': 'live', 'status': 'completed', 'created_at': report['generated_at'], 'events': []}))
    with TestClient(create_app(output)) as client:
        url = '/api/runs/' + run_id
        preview = client.get(url + '/adoption').json()
        payload = {'digest': preview['digest'], 'files': ['handler.go'], 'confirmed': True}
        (root / 'handler.go').write_text(before + '// later edit\n')
        assert client.post(url + '/adoption', json=payload).status_code == 409
        (root / 'handler.go').write_text(before)
        applied = client.post(url + '/adoption', json=payload)
        assert applied.status_code == 200, applied.text
        updated = client.post('/api/projects/' + project['id'] + '/refresh', json={}).json()
        assert updated['id'] != bundle['case']['id'] and not updated['confirmed']
        assert updated['version'] != report['repository']['version']
        fixed = (root / 'handler.go').read_text()
        (root / 'handler.go').write_text(fixed + '// later edit\n')
        assert client.post(url + '/adoption/revert', json={'confirmed': True}).status_code == 409
        (root / 'handler.go').write_text(fixed)
        assert client.post(url + '/adoption/revert', json={'confirmed': True}).json()['status'] == 'reverted'
        assert (root / 'handler.go').read_text() == before
        decision = client.post(url + '/clauses/DOC-001', json={'confirmed': True,
            'document_sha256': report['standard']['document']['sha256'],
            'decision': 'accept_observation', 'reason': 'Source observation checked; deployment remains outside scope.'})
        assert decision.status_code == 200, decision.text
        reviewed = client.get(url + '/reviewed/report.json').json()
        assert reviewed['summary']['clauses_pending'] == 0
        assert json.loads((run / 'report.json').read_text())['summary']['clauses_pending'] == 1
        assert '条款待人工处理' in client.get(url + '/reviewed/report.html').text
    with TestClient(create_app(output)) as client:
        assert len(client.get('/api/runs', params={'project_id': project['id']}).json()) == 1
        assert client.get('/api/runs/' + run_id + '/adoption').json()['record']['status'] == 'reverted'


def test_static_review_can_finish_with_unresolved_findings_without_forcing_a_patch(tmp_path):
    from clauseguard.preparation import prepare_input
    bundle, _ = prepare_input({'profile': 'source-review', 'files': [{'path': 'service.go', 'content': 'package main\nfunc logSecret(password string) { println(password) }\n'}],
        'requirements_document': {'title': 'Policy', 'version': '1', 'text': 'Do not log passwords.'}}, tmp_path / 'inputs')
    engine = AutonomousWorkspace(bundle['case']['id'], tmp_path / 'run', bundle=bundle); engine.prepare()
    engine.record_finding({'requirement_id': 'DOC-001', 'title': 'Password logging', 'severity': 'high', 'file': 'service.go',
        'line_start': 2, 'line_end': 2, 'explanation': 'The implementation logs the supplied password.', 'remediation': 'Requires an owner decision for the shared logging contract.'})
    engine.record_disposition('CG-001', 'needs_decision', 'The shared logging contract requires an owner decision.', [])
    engine.finalize(); team = Collaboration(engine); team.begin('reviewer', 1)
    for section in ('audit', 'changes', 'verification', 'commands'):
        read_all(team, 'reviewer', 'read_evidence', section=section)
    for path in ('standard.json', 'service.go'):
        read_all(team, 'reviewer', 'read_file', path=path)
    team.submit_review('approve', 'Source evidence checked. Password logging remains unresolved; no change is adopted or claimed fixed.', [])
    report = team.decorate(engine.build_report())
    assert report['outcome'] == 'reviewed' and report['findings'][0]['status'] == 'detected'
    assert report['summary']['manual_review'] == 1 and report['summary']['patched'] == report['summary']['verified'] == 0
    assert report['changes'] == [] and report['commands'] == []


@pytest.mark.parametrize('passing', [True, False])
def test_source_review_runs_only_confirmed_tests_and_preserves_failure(tmp_path, passing):
    from clauseguard.preparation import prepare_input
    from clauseguard.sandbox import sandbox_status
    if not sandbox_status()['available']:
        pytest.skip('Verified OS execution boundary unavailable')
    bundle, _ = prepare_input({'profile': 'source-review', 'files': [
        {'path': 'service.py', 'content': 'enabled = True\n'},
        {'path': 'test_service.py', 'content': 'import unittest\nclass Check(unittest.TestCase):\n    def test_enabled(self): self.assertTrue(' + str(passing) + ')\n'}],
        'requirements_document': {'title': 'Service requirements', 'version': '1', 'text': 'Keep the service enabled.'},
        'project_test': {'runtime': 'python', 'arguments': ['-m', 'unittest', 'test_service']}}, tmp_path / 'inputs', protected_tests=['test_service.py'])
    engine = AutonomousWorkspace(bundle['case']['id'], tmp_path / 'run', bundle=bundle); engine.prepare()
    verification = engine.finalize()
    assert verification['status'] == 'not_run'
    assert verification['final_regression']['status'] == ('passed' if passing else 'failed')
    assert verification['final_regression']['project_command']['returncode'] == (0 if passing else 1)
    assert not verification['agent_self_tests']
    if not passing:
        assert engine.build_report()['outcome'] == 'failed'


def test_comparison_requires_same_basis_actual_coverage_and_completed_review(tmp_path):
    previous = {'case_id': 'old', 'input_profile': 'source-review', 'outcome': 'reviewed',
        'repository': {'reviewed_paths': ['api.go', 'other.go']},
        'standard': {'document': {'title': 'Policy', 'version': 'v1', 'sha256': 'a'},
            'review_requirements': [{'id': 'DOC-001', 'text': 'No password logging'}]},
        'findings': [{'id': 'CG-001', 'requirement_id': 'DOC-001', 'file': 'api.go',
            'title': 'Logging', 'evidence': {'snippet': 'log(password)'}}]}
    current = copy.deepcopy(previous); current['findings'] = []
    assert len(compare_runs(current, previous)['no_longer_observed']) == 1
    for mutation in ('coverage', 'document', 'failure'):
        changed = copy.deepcopy(current)
        if mutation == 'coverage': changed['repository']['reviewed_paths'] = ['other.go']
        if mutation == 'document': changed['standard']['document']['sha256'] = 'b'
        if mutation == 'failure': changed['outcome'] = 'failed'
        comparison = compare_runs(changed, previous)
        assert not comparison['no_longer_observed'] and comparison['uncompared_previous'] == ['CG-001']
    broader = copy.deepcopy(previous)
    broader['findings'][0]['evidence']['snippet'] = 'if value:' + chr(10) + '    log(password)'
    narrower = copy.deepcopy(previous)
    from clauseguard.projects import sha
    text = broader["findings"][0]["evidence"]["snippet"]
    (tmp_path/"api.go").write_text(text)
    bundle = {"root":tmp_path,"files":{"api.go":sha(text.encode())}}
    broader["findings"][0].update(line_start=1,line_end=2)
    narrower["findings"][0].update(line_start=2,line_end=2)
    comparison = compare_runs(narrower, broader, current_bundle=bundle, previous_bundle=bundle)
    assert len(comparison['continuing']) == 1 and not comparison['new'] and not comparison['no_longer_observed']
    duplicate = copy.deepcopy(narrower['findings'][0]); duplicate['id'] = 'CG-002'
    duplicate['evidence']['snippet'] = 'if value:'
    duplicate.update(line_start=1,line_end=1)
    narrower['findings'].append(duplicate)
    ambiguous = compare_runs(narrower, broader, current_bundle=bundle, previous_bundle=bundle)
    assert ambiguous['uncompared_current'] == ['CG-001', 'CG-002'] and ambiguous['uncompared_previous'] == ['CG-001']
    assert not ambiguous['new'] and not ambiguous['no_longer_observed']
    previous['input_profile'] = current['input_profile'] = 'web-accessibility'
    previous['standard'] = current['standard'] = {'name': 'WCAG', 'version': '4.11', 'requirements': [{'id': 'DOC-001'}]}
    previous['outcome'] = current['outcome'] = 'verified'
    previous['scope'] = {'assessed_pages': ['api.go', 'other.go']}
    current['scope'] = {'assessed_pages': ['other.go']}
    assert compare_runs(current, previous)['uncompared_previous'] == ['CG-001']
