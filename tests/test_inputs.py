"""Public static-HTML intake and host acceptance; these tests do not call models."""
import json
import shutil

import pytest
from fastapi.testclient import TestClient

from clauseguard.autonomous import AutonomousWorkspace
from clauseguard.config import ModelSettings
from clauseguard.inputs import DEFAULT_BUNDLE, html_form_checks, load_bundle
from clauseguard.reporting import write_report
from clauseguard.sandbox import sandbox_status
from clauseguard.server import create_app


PAGE = 'accessibility/html/bad-form.html'


def labelled(source):
    return (source.replace('<p>Enter your name:</p>', '<label for="person-name">Enter your name:</label>')
            .replace('name="name"', 'name="name" id="person-name"')
            .replace('<p>Enter your age:</p>', '<label for="person-age">Enter your age:</label>')
            .replace('name="age"', 'name="age" id="person-age"'))


@pytest.mark.parametrize('mutation', ['hash', 'traversal', 'profile', 'standard-url'])
def test_bundle_rejects_changed_sources_paths_and_unregistered_checks(tmp_path, mutation):
    root = tmp_path / 'bundle'
    shutil.copytree(DEFAULT_BUNDLE.parent, root)
    path = root / 'bundle.json'
    data = json.loads(path.read_text())
    if mutation == 'hash':
        (root / 'source' / PAGE).write_text('changed upstream source')
    elif mutation == 'traversal':
        data['source_root'] = '../elsewhere'
    elif mutation == 'profile':
        data['verification']['profile'] = 'execute-arbitrary-host-code'
    else:
        standard = json.loads((root / 'requirements.json').read_text())
        standard['requirements'][0]['source_url'] = 'javascript:invalid()'
        (root / 'requirements.json').write_text(json.dumps(standard))
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        load_bundle(path)


@pytest.mark.parametrize('mutation', ['none', 'swapped', 'duplicate-id', 'disabled', 'hidden', 'removed', 'outside-form'])
def test_static_form_checks_bind_correct_visible_labels_and_preserve_controls(mutation):
    bundle = load_bundle(DEFAULT_BUNDLE)
    before = {PAGE: (bundle['root'] / PAGE).read_text()}
    fixed = labelled(before[PAGE])
    checks = html_form_checks(before, {PAGE: fixed}, bundle['verification']['targets'])
    assert all(c['status'] == 'pass' for c in checks)
    if mutation == 'none':
        altered = before[PAGE]
    elif mutation == 'swapped':
        altered = fixed.replace('for="person-name"', 'for="person-age"')
    elif mutation == 'duplicate-id':
        altered = fixed.replace('id="person-age"', 'id="person-name"')
    elif mutation == 'disabled':
        altered = fixed.replace('name="name"', 'name="name" disabled')
    elif mutation == 'hidden':
        altered = fixed.replace('<label for="person-name"', '<label hidden for="person-name"')
    elif mutation == 'removed':
        altered = fixed.replace('        <input type="text" name="age" id="person-age">', '')
    else:
        altered = fixed.replace('<form>', '<form></form>')
    broken = html_form_checks(before, {PAGE: altered}, bundle['verification']['targets'])
    assert any(c['status'] == 'fail' for c in broken)


def test_public_bundle_uses_real_sandbox_and_preserves_legal_context(tmp_path):
    if not sandbox_status()['available']:
        pytest.skip('Actual macOS Seatbelt required')
    bundle = load_bundle(DEFAULT_BUNDLE)
    workspace = AutonomousWorkspace(bundle['case']['id'], tmp_path.resolve() / 'run', bundle=bundle)
    workspace.prepare()
    try:
        assert workspace._before['checks_passed'] == 4 and workspace._before['checks_total'] == 6
        assert 'Directive (EU) 2016/2102' in workspace.read_file('standard.json')['content']
        workspace.record_finding({'requirement_id': '1.3.1', 'title': 'Unassociated visible form captions',
            'severity': 'medium', 'file': PAGE, 'line_start': 12, 'line_end': 17,
            'explanation': 'Visible instructions lack an association with the named inputs.',
            'remediation': 'Associate the original instructions without altering the form controls.'})
        workspace.write_file(PAGE, labelled(workspace._baseline[PAGE].decode()))
        first = workspace.finalize()
        assert first['status'] == 'passed' and first['final_regression']['status'] == 'failed'
        workspace.write_file('tests/nested/test_labels.py', chr(10).join([
            'import unittest', 'from pathlib import Path', 'class Labels(unittest.TestCase):',
            '    def test_caption_is_labelled(self):',
            '        self.assertIn("person-name", Path("' + PAGE + '").read_text())']))
        workspace.record_disposition('CG-001', 'addressed', 'Preserve controls and associate original captions.', [PAGE, 'tests/nested/test_labels.py'])
        verification = workspace.finalize()
        assert verification['checks_passed'] == verification['checks_total'] == 6
        assert verification['final_regression']['status'] == 'passed'
        report = workspace.build_report()
        assert report['outcome'] == 'verified'
        assert report['legal_assessment']['status'] == 'context_required'
        finding = report['findings'][0]
        assert finding['cwe'] == '' and finding['requirement']['id'] == '1.3.1'
        assert '/blob/' + bundle['repository']['commit'] + '/' + PAGE in finding['source_url']
        html = write_report(report, tmp_path / 'export')['report.html'].read_text()
        assert '法律适用待确认' in html and 'Directive (EU) 2016/2102' in html
    finally:
        workspace.cancel()


def test_workbench_registers_local_bundle_without_exposing_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(ModelSettings, 'from_env', classmethod(lambda cls: ModelSettings(
        model='test-no-model', api_base='https://invalid.local', api_key='')))
    replay = tmp_path / 'recordings' / 'mdn-form' / 'report.json'
    replay.parent.mkdir(parents=True)
    replay.write_text(json.dumps({'schema_version': '2.0', 'case_id': 'mdn-form',
                                  'input_profile': 'html-form-labels',
                                  'agent': {'mode': 'live', 'completed': True},
                                  'repository': load_bundle(DEFAULT_BUNDLE)['repository'],
                                  'standard': load_bundle(DEFAULT_BUNDLE)['standard']}))
    with TestClient(create_app(tmp_path / 'runs', replay_root=replay.parent.parent, bundle_path=DEFAULT_BUNDLE)) as client:
        config = client.get('/api/config').json()
        assert config['default_case'] == 'mdn-form' and config['replay_available']
        assert next(c for c in config['cases'] if c['id'] == 'mdn-form')['recorded_findings'] is None
        case = next(c for c in config['cases'] if c['id'] == 'mdn-form')
        assert case['standard']['requirements'][0]['id'] == '1.3.1'
        assert case['standard']['legal_context']['article_id'] == 'Article 4'
        assert case['repository']['url'] == 'https://github.com/mdn/learning-area'
        assert 'root' not in case and 'files' not in case
        assert client.post('/api/runs', json={'case_id': 'unknown'}).status_code == 422
        assert client.post('/api/runs', json={'case_id': 'mdn-form', 'mode': 'unsupported'}).status_code == 422

@pytest.mark.parametrize('change', ['id', 'text', 'version'])
def test_profile_cannot_claim_unsupported_requirements(tmp_path, change):
    import json
    import shutil
    target = tmp_path / 'bundle'
    shutil.copytree(DEFAULT_BUNDLE.parent, target)
    path = target / 'requirements.json'
    standard = json.loads(path.read_text())
    if change == 'version': standard['version'] = 'Unreviewed version'
    else: standard['requirements'][0][change] = 'Different requirement'
    path.write_text(json.dumps(standard))
    with pytest.raises(ValueError, match='1.3.1'):
        load_bundle(target / 'bundle.json')

@pytest.mark.parametrize('damage', ['constraint', 'form-target', 'script', 'visible-copy'])
def test_label_repairs_preserve_unrelated_static_behavior(damage):
    from clauseguard.inputs import html_form_checks
    original = '<h1>Contact</h1><form action="/feedback" method="post" target="_self"><span>Email:</span><input type="email" name="email" pattern=".+@.+" required><button>Send</button></form><script>const version = 1;</script>'
    repaired = original.replace('<span>Email:</span>', '<label for="email">Email:</label>').replace('name="email"', 'name="email" id="email"')
    targets = {'form.html': {'email':'Email:'}}
    assert all(c['status']=='pass' for c in html_form_checks({'form.html':original},{'form.html':repaired},targets))
    if damage=='constraint': repaired=repaired.replace('pattern=".+@.+"', '')
    elif damage=='form-target': repaired=repaired.replace('target="_self"', '')
    elif damage=='script': repaired=repaired.replace('const version = 1;', 'const version = 2;')
    else: repaired=repaired.replace('<h1>Contact</h1>', '')
    result=html_form_checks({'form.html':original},{'form.html':repaired},targets)
    assert any(c['status']=='fail' for c in result if c['kind']=='regression')
    assert all(c['status']=='pass' for c in result if c['kind']=='accessibility')
