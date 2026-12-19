"""Lifecycle and SDK boundary checks for the static-form orchestrator."""
import asyncio
import json
import threading
import time
from types import SimpleNamespace
import pytest
import clauseguard.agent as agent_module
from clauseguard.agent import run_audit, _blocking
from clauseguard.inputs import DEFAULT_BUNDLE, load_bundle
from clauseguard.sandbox import sandbox_status
from support import SETTINGS, complete_script, install_sdk, PAGE

@pytest.mark.parametrize('retry,fail_reporter', [(False, False), (True, False), (False, True)])
def test_roles_handoffs_repair_retry_and_cleanup(tmp_path, monkeypatch, retry, fail_reporter):
    if not sandbox_status()['available']: pytest.skip('Actual Seatbelt required')
    state, script = complete_script(retry=retry, fail_reporter=fail_reporter, assert_nulls=True)
    runner = install_sdk(monkeypatch, script)
    report = asyncio.run(run_audit(tmp_path.resolve() / 'run', settings=SETTINGS))
    assert runner.resource_mgr.tools == {}
    assert report['outcome'] == ('failed' if fail_reporter else 'verified')
    assert report['agent']['completed'] is (not fail_reporter)
    assert report['verification']['checks_passed'] == 6
    if retry: assert state.calls.count(('repairer', 2)) == state.calls.count(('reviewer', 2)) == 1
    standard_calls = [e for e in report['timeline'] if e.get('tool') == 'read_file' and e.get('arguments', {}).get('path') == 'standard.json']
    assert any(e.get('result', {}).get('lines') and e['result'].get('content') for e in standard_calls)
    assert standard_calls and all('offset' not in e['arguments'] and 'limit' not in e['arguments'] for e in standard_calls)
    assert any(e.get('result', {}).get('error') for e in report['timeline'] if e.get('tool') == 'read_file' and e.get('arguments', {}).get('path') is None)

@pytest.mark.parametrize('read_all', [False, True])
def test_inspector_reads_confirmed_targets_instead_of_extension_guessing(tmp_path, monkeypatch, read_all):
    if not sandbox_status()['available']: pytest.skip('Actual Seatbelt required')
    from clauseguard.preparation import prepare_input
    from support import labelled
    source = labelled((load_bundle(DEFAULT_BUNDLE)['root'] / PAGE).read_text())
    paths = ['site/form.htm', 'other/index.html']
    bundle, _ = prepare_input({'files': [{'path': p, 'content': source} for p in paths]}, tmp_path / 'inputs')
    async def script(role, attempt, tools):
        if role == 'inspector':
            await tools['read_file'](path='standard.json')
            for path in paths if read_all else paths[:1]: await tools['read_file'](path=path)
        else: raise RuntimeError('Synthetic stage reached after implementation-read gate')
    install_sdk(monkeypatch, script)
    report = asyncio.run(run_audit(tmp_path.resolve() / 'run', bundle=bundle, settings=SETTINGS))
    stages = report['collaboration']['runs']
    assert (stages[0]['status'] == 'completed') is read_all
    assert [s['role'] for s in stages] == (['inspector', 'repairer'] if read_all else ['inspector'])

def test_cancellation_saves_artifacts_and_reaps_stage(tmp_path, monkeypatch):
    if not sandbox_status()['available']: pytest.skip('Actual Seatbelt required')
    async def scenario():
        ready = asyncio.Event()
        async def script(role, attempt, tools):
            await tools['read_file'](path='standard.json'); await tools['read_file'](path=PAGE)
            ready.set(); await asyncio.Event().wait()
        runner = install_sdk(monkeypatch, script)
        task = asyncio.create_task(run_audit(tmp_path.resolve() / 'cancelled', settings=SETTINGS))
        await asyncio.wait_for(ready.wait(), 3); task.cancel()
        with pytest.raises(asyncio.CancelledError): await task
        assert runner.resource_mgr.tools == {}
    asyncio.run(scenario())
    report = json.loads((tmp_path / 'cancelled/report.json').read_text())
    assert report['outcome'] == 'failed' and not report['agent']['completed']
    assert all((tmp_path / 'cancelled' / name).is_file() for name in ('report.html', 'report.json', 'trace.json', 'changes.patch'))

def test_budget_timeout_is_not_user_cancellation(tmp_path, monkeypatch):
    if not sandbox_status()['available']: pytest.skip('Actual Seatbelt required')
    original = asyncio.timeout
    monkeypatch.setattr(agent_module.asyncio, 'timeout', lambda seconds: original(.03))
    async def script(role, attempt, tools): await asyncio.Event().wait()
    runner = install_sdk(monkeypatch, script)
    report = asyncio.run(run_audit(tmp_path.resolve() / 'timeout', settings=SETTINGS))
    assert report['outcome'] == 'failed' and '600 秒总预算' in report['error']
    assert runner.resource_mgr.tools == {}

def test_native_transient_retry_is_bounded_and_recorded(tmp_path, monkeypatch):
    from openjiuwen.core.single_agent.rail import AgentCallbackContext
    state, script = complete_script()
    runner = install_sdk(monkeypatch, script)
    original = runner.run_agent
    async def run_with_timeout(agent, inputs):
        if agent.card.id.endswith("-inspector-1"):
            observer = agent.rails[0]
            ctx = AgentCallbackContext(agent=agent, exception=TimeoutError("transient timeout"))
            await observer.on_model_exception(ctx)
            assert ctx.consume_retry_request() is not None
            await observer.on_model_exception(ctx)
            assert ctx.consume_retry_request() is None
            ctx.exception = RuntimeError("invalid api key")
            await observer.on_model_exception(ctx)
            assert ctx.consume_retry_request() is None
        return await original(agent, inputs)
    runner.run_agent = staticmethod(run_with_timeout)
    report = asyncio.run(run_audit(tmp_path.resolve() / "retry", settings=SETTINGS))
    assert report["outcome"] == "verified"
    retries = [e for e in report["timeline"] if e.get("failure_stage") == "model"]
    assert len(retries) == 1 and retries[0]["retry"] == 1
    assert runner.resource_mgr.tools == {}

def test_old_evidence_is_not_overwritten(tmp_path):
    target = tmp_path / 'existing'; target.mkdir(); original = target / 'report.json'; original.write_text('old evidence')
    with pytest.raises(ValueError, match='输出目录必须为空'): asyncio.run(run_audit(target, settings=SETTINGS))
    assert original.read_text() == 'old evidence'

def test_repeated_cancellation_waits_for_worker():
    started, release = threading.Event(), threading.Event()
    class Worker:
        def __init__(self): self.cancelled = False
        def work(self): started.set(); release.wait(2); return 'joined'
        def cancel(self): self.cancelled = True; release.set()
    worker = Worker()
    async def scenario():
        task = asyncio.create_task(_blocking(worker.work))
        while not started.is_set(): await asyncio.sleep(.001)
        task.cancel(); task.cancel()
        with pytest.raises(asyncio.CancelledError): await task
        assert worker.cancelled and task.done()
    asyncio.run(scenario())

def test_native_sdk_validation_is_recorded_and_model_can_retry(tmp_path, monkeypatch):
    if not sandbox_status()['available']: pytest.skip('Actual Seatbelt required')
    _, base = complete_script(assert_nulls=True)
    async def script(role, attempt, tools):
        if role == 'reviewer':
            missing = await tools['submit_review'](decision='approve', summary='Missing required issues')
            assert 'error' in missing and 'issues' in missing['error']
            unknown = await tools['submit_review'](decision='approve', summary='Unknown parameter', issues=[], unexpected=None)
            assert 'error' in unknown and 'unexpected' in unknown['error']
        await base(role, attempt, tools)
    runner = install_sdk(monkeypatch, script, native_tools=True)
    report = asyncio.run(run_audit(tmp_path.resolve() / 'native-sdk', settings=SETTINGS))
    assert report['outcome'] == 'verified' and report['agent']['completed']
    assert runner.resource_mgr.tools == {}
    rejected = [e for e in report['timeline'] if e.get('tool') == 'submit_review' and e.get('status') == 'failed']
    assert len(rejected) == 2
    assert {e['result']['failure_stage'] for e in rejected} == {'sdk', 'arguments'}
    assert all(e['sdk_tool_call_id'] and e['call_id'] and e['agent_id'] for e in rejected)
    ids = {e['call_id'] for e in report['timeline'] if e.get('tool')}
    assert len(ids) == report['agent']['tools_called']
    assert report['collaboration']['reviews'][-1]['decision'] == 'approve'
