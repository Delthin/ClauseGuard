"""Owned local Seatbelt probes: never touch credentials or external services."""
import json
import os
from pathlib import Path
import signal
import subprocess
import threading
import time

import pytest

import clauseguard.sandbox as sandbox
from clauseguard.sandbox import OUTPUT_LIMIT, SandboxError, SeatbeltSandbox, sandbox_status


@pytest.fixture
def runner(tmp_path):
    if not sandbox_status()['available']:
        pytest.skip('Actual macOS Seatbelt required (no unsandboxed fallback)')
    workspace = tmp_path.resolve() / 'workspace'
    workspace.mkdir()
    return SeatbeltSandbox(workspace)


def test_status_and_fail_closed_on_unsupported_platform(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox.sys, 'platform', 'unsupported')
    assert sandbox_status()['available'] is False
    with pytest.raises(SandboxError, match='no unsandboxed fallback'):
        SeatbeltSandbox(tmp_path.resolve())


def test_decode_output_redacts_workspace_and_preserves_tap_summary(tmp_path):
    workspace = tmp_path / 'workspace'
    captured = {
        'stdout': bytearray(f'# {workspace}/test_site.mjs\n# tests 2\n# pass 1\n# skipped 1\n', 'utf-8'),
        'stderr': bytearray(f'cwd: {workspace}\nother: {tmp_path}/original\n', 'utf-8'),
    }
    decoded, truncated = sandbox._decode_output(captured, workspace, False)

    assert not truncated
    assert decoded == {
        'stdout': '# <workspace>/test_site.mjs\n# tests 2\n# pass 1\n# skipped 1\n',
        'stderr': f'cwd: <workspace>\nother: {tmp_path}/original\n',
    }


def test_actual_probe_environment_file_symlink_network_and_stdin(runner, monkeypatch):
    monkeypatch.setenv('CLAUSEGUARD_SYNTHETIC_SECRET', 'not-a-real-secret')
    status = runner.probe()
    assert status['available'] is True
    assert {'clean_environment', 'stdin_devnull', 'outside_read_write_denied',
            'symlink_read_write_denied', 'network_denied'} <= set(status['checks'])
    assert not list(runner.workspace.glob('probe-*'))
    result = runner.execute(['-c', 'import os,sys,json; print(json.dumps({"env":dict(os.environ),"stdin":sys.stdin.read(),"flags":[sys.flags.no_site,sys.dont_write_bytecode]}))'])
    data = json.loads(result['stdout'])
    assert result['returncode'] == 0
    assert 'CLAUSEGUARD_SYNTHETIC_SECRET' not in data['env']
    assert data['stdin'] == ''
    assert data['flags'] == [1, True]
    assert 'PYTHONPATH' not in data['env']


def test_reserved_standard_and_external_execution_denied(runner):
    result = runner.execute(['-c', '''import pathlib, subprocess
try:
    pathlib.Path('standard.json').write_text('forged')
except PermissionError:
    pass
else:
    raise AssertionError('reserved standard writable')
try:
    subprocess.run(['/bin/sh', '-c', 'echo forbidden'], check=True)
except PermissionError:
    pass
else:
    raise AssertionError('shell execution allowed')
print('denied')
'''])
    assert result['returncode'] == 0, result['stderr']
    assert result['stdout'].strip() == 'denied'
    assert not (runner.workspace / 'standard.json').exists()


def test_workspace_paths_in_stdout_and_traceback_preserve_unittest_summary(runner):
    (runner.workspace / 'test_paths.py').write_text("""import os
import unittest

class Paths(unittest.TestCase):
    def test_failure(self):
        print(os.getcwd())
        self.fail("check failed")

    @unittest.skip("not run")
    def test_skipped(self):
        pass
""", encoding='utf-8')
    result = runner.execute(['-m', 'unittest', 'test_paths'])

    assert result['returncode'] == 1
    assert not result['truncated']
    assert result['stdout'] == '<workspace>\n'
    assert str(runner.workspace) not in result['stderr']
    assert 'File "<workspace>/test_paths.py"' in result['stderr']
    assert 'Ran 2 tests' in result['stderr']
    assert 'FAILED (failures=1, skipped=1)' in result['stderr']


@pytest.mark.parametrize('arguments', [[], '-c print(1)', ['-E'], ['/bin/sh'], ['../other.py'], ['-c'], ['-m'], ['-c', '\x00']])
def test_python_argument_contract(runner, arguments):
    with pytest.raises(ValueError):
        runner.execute(arguments)


def test_bounded_combined_output_even_invalid_utf8(runner):
    result = runner.execute(['-c', 'import os; os.write(1,b"\\xff"*40000); os.write(2,b"e"*40000)'])
    assert result['returncode'] == 0
    assert result['truncated'] is True
    assert len((result['stdout'] + result['stderr']).encode()) <= OUTPUT_LIMIT
    assert result['id'].startswith('cmd-')
    next_result = runner.execute(['--version'])
    assert next_result['id'] != result['id']
    assert next_result['returncode'] == 0


def test_timeout_reaps_owned_group_including_child(runner, monkeypatch):
    cleanup_calls = []
    original_stop = sandbox._stop_group

    def counted_stop(process):
        cleanup_calls.append(process.pid)
        original_stop(process)

    monkeypatch.setattr(sandbox, '_stop_group', counted_stop)
    result = runner.execute(['-c', '''import os,time,signal,pathlib
pathlib.Path('group').write_text(str(os.getpgrp()))
child=os.fork()
if child == 0:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    pathlib.Path('child').write_text(str(os.getpid()))
    time.sleep(1)
    pathlib.Path('escaped-write').write_text('not cleaned up')
else:
    time.sleep(60)
'''], timeout=0.4)
    assert result['timed_out'] is True
    assert result['returncode'] != 0
    assert result['duration_s'] < 3
    assert len(cleanup_calls) == 1  # never signal a reaped group a second time
    group = int((runner.workspace / 'group').read_text())
    assert group != os.getpgrp()
    child = int((runner.workspace / 'child').read_text())
    # A zombie may remain until launchd reaps it, but it cannot execute/write.
    state = subprocess.run(['/bin/ps', '-o', 'stat=', '-p', str(child)], capture_output=True, text=True).stdout.strip()
    assert not state or state.startswith('Z')
    assert not (runner.workspace / 'escaped-write').exists()


def test_cancellation_reaps_running_command(runner):
    results = []
    worker = threading.Thread(target=lambda: results.append(runner.execute([
        '-c', "import pathlib,time; pathlib.Path('started').touch(); time.sleep(60)"])))
    worker.start()
    deadline = time.monotonic() + 3
    while not (runner.workspace / 'started').exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert (runner.workspace / 'started').exists()
    runner.cancel()
    worker.join(timeout=3)
    assert not worker.is_alive()
    assert results[0]['cancelled'] is True
    assert results[0]['timed_out'] is False
    assert results[0]['returncode'] != 0
    with pytest.raises(SandboxError, match='cancelled'):
        runner.execute(['--version'])


def test_baseexception_still_cleans_process_group(runner, monkeypatch):
    original_popen = sandbox.subprocess.Popen
    original_selector = sandbox.selectors.DefaultSelector
    owned = []

    def capture(*args, **kwargs):
        process = original_popen(*args, **kwargs)
        owned.append(process)
        return process

    class InterruptedSelector(original_selector):
        def select(self, timeout=None):
            raise KeyboardInterrupt('synthetic cancellation')

    monkeypatch.setattr(sandbox.subprocess, 'Popen', capture)
    monkeypatch.setattr(sandbox.selectors, 'DefaultSelector', InterruptedSelector)
    with pytest.raises(KeyboardInterrupt, match='synthetic cancellation'):
        runner.execute(['-c', 'import time; time.sleep(60)'])
    assert len(owned) == 1
    assert owned[0].poll() is not None
    with pytest.raises(ProcessLookupError):
        os.killpg(owned[0].pid, 0)


def test_nonblocking_private_input_also_obeys_timeout(runner):
    result = runner.execute(['-c', 'import time; time.sleep(60)'], timeout=0.2,
                            trusted_input=b'x' * OUTPUT_LIMIT)
    assert result['timed_out'] is True
    assert result['duration_s'] < 3


def test_symlink_workspace_ancestor_rejected(tmp_path):
    root = tmp_path.resolve()
    target = root / 'target'
    target.mkdir()
    link = root / 'link'
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(SandboxError, match='Symlink'):
        sandbox._safe_directory(link / 'child')
