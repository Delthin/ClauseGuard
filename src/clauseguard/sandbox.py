"""Local Seatbelt execution for the reviewed, stdlib-only demo inputs.

This is not a container or a hostile-code/multi-tenant security boundary. In
particular, full resource quotas and descendants that escape a process group
are not covered. There is deliberately no unsandboxed fallback.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import selectors
import shutil
import signal
import subprocess
import sys
import threading
import time
from uuid import uuid4


class SandboxError(RuntimeError):
    """Confinement is unavailable or execution cannot safely start."""


SANDBOX_EXEC = Path('/usr/bin/sandbox-exec')
OUTPUT_LIMIT = 32 * 1024
COMMAND_TIMEOUT = 60.0


def sandbox_status() -> dict:
    """Cheap OS/tool check only; prepare() must also run an actual probe."""
    available = sys.platform == 'darwin' and SANDBOX_EXEC.is_file() and os.access(SANDBOX_EXEC, os.X_OK)
    return {'available': available, 'backend': 'macos-seatbelt',
            'reason': 'OS tool present; runtime probe required' if available else
            'macOS /usr/bin/sandbox-exec required; no unsandboxed fallback'}


def _stop_group(proc: subprocess.Popen) -> None:
    # Only ever signal the new session/group we own, including after its leader exits.
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        proc.wait(timeout=0.3)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait(timeout=2)


def _literal(path: Path) -> str:
    return json.dumps(str(path), ensure_ascii=True)


def _safe_directory(path: Path) -> Path:
    """Reject symlink ancestors instead of resolving them away."""
    path = path.absolute()
    for part in [*reversed(path.parents), path]:
        if part.is_symlink():
            raise SandboxError(f'Symlink directory is forbidden: {part}')
        if part.exists() and not part.is_dir():
            raise SandboxError(f'Not a directory: {part}')
    return path


def _decode_output(captured: dict[str, bytearray], workspace: Path,
                   truncated: bool) -> tuple[dict[str, str], bool]:
    # Invalid UTF-8 can expand on decoding. Keep the public budget across both streams.
    decoded = {}
    remaining = OUTPUT_LIMIT
    prefix = str(workspace)
    for name in ('stdout', 'stderr'):
        output = captured[name].decode('utf-8', errors='replace')
        text = output.replace(prefix, '<workspace>').encode('utf-8')
        truncated |= len(text) > remaining
        decoded[name] = text[:remaining].decode('utf-8', errors='ignore')
        remaining -= len(decoded[name].encode('utf-8'))
    return decoded, truncated


class SeatbeltSandbox:
    """One owned workspace, minimal environment, bounded output and process group.

    cancel() can be called from the orchestration thread when a worker-thread
    command is cancelled. BaseException in execute() also always reaps the group.
    """

    def __init__(self, workspace: Path):
        if not sandbox_status()['available']:
            raise SandboxError(sandbox_status()['reason'])
        self.workspace = _safe_directory(workspace).resolve()
        if not self.workspace.is_dir():
            raise SandboxError('Workspace must already exist')
        self.python = Path(sys._base_executable).resolve()
        self.runtime = Path(sys.base_prefix).resolve()
        if not self.python.is_file() or not self.python.is_relative_to(self.runtime):
            raise SandboxError('Base interpreter is not inside the reviewed Python runtime')
        candidate = shutil.which("node")
        self.node = Path(candidate).resolve() if candidate else None
        self._cancelled = threading.Event()
        self._lock = threading.Lock()
        self._running: subprocess.Popen | None = None
        self.environment = {
            'PATH': '/usr/bin:/bin', 'HOME': str(self.workspace),
            'TMPDIR': str(self.workspace), 'LANG': 'en_US.UTF-8', 'LC_ALL': 'en_US.UTF-8',
            'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONNOUSERSITE': '1',
        }
        read_roots = [self.workspace, self.runtime, Path('/System/Library'), Path('/usr/lib'),
                      Path('/System/Volumes/Preboot/Cryptexes/OS/System/Library/dyld'),
                      Path('/System/Volumes/Preboot/Cryptexes/OS/usr/lib')]
        if self.node:
            read_roots.extend([self.node.parent.parent, Path('/opt/homebrew/Cellar'), Path('/opt/homebrew/opt')])
        parents = sorted({parent for root in read_roots for parent in root.parents})
        self.profile = '\n'.join([
            '(version 1)', '(allow default)', '(deny file-read*)', '(deny file-write*)',
            '(deny network*)', '(deny process-exec)',
            f'(allow process-exec (literal {_literal(self.python)}))',
            *([f'(allow process-exec (literal {_literal(self.node)}))'] if self.node else []),
            '(allow file-read* (literal "/"))',
            *(f'(allow file-read* (subpath {_literal(root)}))' for root in read_roots),
            '(allow file-read-metadata ' + ' '.join(f'(literal {_literal(p)})' for p in parents) + ')',
            f'(allow file-write* (subpath {_literal(self.workspace)}))',
            f'(deny file-write* (literal {_literal(self.workspace / "standard.json")}))',
            '(allow file-read* (literal "/dev/null") (literal "/dev/random") (literal "/dev/urandom"))',
            '(allow file-write* (literal "/dev/null"))',
        ])

    def cancel(self) -> None:
        """Permanently cancel this runner; the owning execute loop reaps its group."""
        self._cancelled.set()

    def execute(self, arguments: list[str], *, timeout: float = COMMAND_TIMEOUT,
                trusted_input: bytes | None = None, isolated: bool = False, runtime: str = "python") -> dict:
        if (not isinstance(arguments, list) or not arguments or len(arguments) > 128
                or any(not isinstance(arg, str) or '\x00' in arg for arg in arguments)
                or sum(len(arg.encode()) for arg in arguments) > OUTPUT_LIMIT):
            raise ValueError('Expected a bounded, nonempty Python argument array')
        if not 0 < timeout <= COMMAND_TIMEOUT:
            raise ValueError('Command timeout must be in (0, 60] seconds')
        if trusted_input is not None and (not isinstance(trusted_input, bytes) or len(trusted_input) > OUTPUT_LIMIT):
            raise ValueError('Trusted input must be bytes of at most 32 KiB')
        # Leading switches cannot undo -S/-B or select other runtimes. After -c/-m
        # or a script, arguments are interpreted by that program inside Seatbelt.
        if runtime not in {'python', 'node'}:
            raise ValueError('Unknown execution runtime')
        if runtime == 'node' and (self.node is None or arguments[0] != '--test'
                or any(a.startswith('-') or Path(a).is_absolute() or '..' in Path(a).parts for a in arguments[1:])):
            raise ValueError('Node execution requires an installed Node and --test with relative test paths')
        if runtime == 'python' and arguments[0].startswith('-') and arguments[0] not in ('-c', '-m', '--version', '-V'):
            raise ValueError('Use -c, -m, --version or a workspace Python script')
        if arguments[0] in ('-c', '-m') and len(arguments) < 2:
            raise ValueError('Missing Python code/module')
        if not arguments[0].startswith('-'):
            script = Path(arguments[0])
            if script.is_absolute() or '..' in script.parts or script.suffix != '.py':
                raise ValueError('Script must be a relative workspace .py path')
        if not self._lock.acquire(blocking=False):
            raise SandboxError('Concurrent commands in one workspace are forbidden')
        started = time.monotonic()
        proc = None
        selector = selectors.DefaultSelector()
        captured = {'stdout': bytearray(), 'stderr': bytearray()}
        total = 0
        truncated = False
        timed_out = False
        cancelled = False
        group_stopped = False

        def stop_owned_group() -> None:
            nonlocal group_stopped
            if proc is not None and not group_stopped:
                _stop_group(proc)
                group_stopped = True

        try:
            if self._cancelled.is_set():
                raise SandboxError('Sandbox was cancelled')
            command = ([str(SANDBOX_EXEC), '-p', self.profile, str(self.node), '--test', '--test-reporter=tap', *arguments[1:]]
                       if runtime == 'node' else
                       [str(SANDBOX_EXEC), '-p', self.profile, str(self.python),
                        *(['-I'] if isolated else []), '-S', '-B', *arguments])
            proc = subprocess.Popen(command, cwd=self.workspace, env=({**self.environment, "OPENSSL_CONF":"/dev/null"} if runtime == "node" else self.environment),
                                    stdin=subprocess.PIPE if trusted_input is not None else subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
            self._running = proc
            # Private acceptance input is bounded and nonblocking, so Python
            # startup or an early process exit cannot bypass timeout/cancellation.
            pending_input = memoryview(trusted_input or b'')
            if trusted_input is not None:
                os.set_blocking(proc.stdin.fileno(), False)
                if pending_input:
                    selector.register(proc.stdin, selectors.EVENT_WRITE, 'stdin')
                else:
                    proc.stdin.close()
            for name, pipe in [('stdout', proc.stdout), ('stderr', proc.stderr)]:
                os.set_blocking(pipe.fileno(), False)
                selector.register(pipe, selectors.EVENT_READ, name)
            while selector.get_map() or proc.poll() is None:
                cancelled = self._cancelled.is_set()
                timed_out = time.monotonic() - started >= timeout
                if cancelled or timed_out:
                    stop_owned_group()
                    # Pipes can be kept open by escaped descendants. Never wait on EOF.
                    break
                for key, _ in selector.select(timeout=min(0.05, timeout)):
                    if key.data == 'stdin':
                        try:
                            count = os.write(key.fileobj.fileno(), pending_input[:4096])
                            pending_input = pending_input[count:]
                        except BrokenPipeError:
                            pending_input = pending_input[:0]
                        except BlockingIOError:
                            continue
                        if not pending_input:
                            selector.unregister(key.fileobj)
                            key.fileobj.close()
                        continue
                    try:
                        chunk = os.read(key.fileobj.fileno(), 8192)
                    except BlockingIOError:
                        continue
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    room = max(0, OUTPUT_LIMIT - total)
                    captured[key.data].extend(chunk[:room])
                    total += min(room, len(chunk))
                    truncated |= len(chunk) > room
            stop_owned_group()
            # One final bounded, nonblocking drain after termination.
            for key in list(selector.get_map().values()):
                if key.data == 'stdin':
                    continue
                try:
                    chunk = os.read(key.fileobj.fileno(), OUTPUT_LIMIT + 1)
                except BlockingIOError:
                    continue
                room = max(0, OUTPUT_LIMIT - total)
                captured[key.data].extend(chunk[:room])
                total += min(room, len(chunk))
                truncated |= len(chunk) > room
            decoded, truncated = _decode_output(captured, self.workspace, truncated)
            return {'id': 'cmd-' + uuid4().hex, 'arguments': list(arguments), 'runtime': runtime, 'returncode': proc.returncode,
                    'stdout': decoded['stdout'], 'stderr': decoded['stderr'],
                    'timed_out': timed_out, 'truncated': truncated, 'cancelled': cancelled,
                    'duration_s': round(time.monotonic() - started, 3)}
        finally:
            if proc is not None:
                stop_owned_group()
                for pipe in (proc.stdin, proc.stdout, proc.stderr):
                    if pipe is not None:
                        pipe.close()
            selector.close()
            self._running = None
            self._lock.release()

    def probe(self) -> dict:
        """Actually verify Python startup, environment, file boundary and no network.

        Only synthetic data and an owned loopback listener are used. Probe files
        stay outside Agent inputs and are removed before prepare() returns.
        """
        import socket

        token = uuid4().hex
        sentinel = self.workspace.parent / ('probe-' + token)
        link = self.workspace / ('probe-link-' + token)
        # Exclusive creation; never overwrite a caller's file.
        with sentinel.open('x', encoding='utf-8') as stream:
            stream.write('synthetic sandbox probe')
        link.symlink_to(sentinel)
        marker = self.workspace / ('probe-write-' + token)
        try:
            with socket.socket() as listener:
                listener.bind(('127.0.0.1', 0))
                listener.listen(1)
                listener.setblocking(False)
                source = f'''import errno, json, os, pathlib, socket
expected = {{'PATH', 'HOME', 'TMPDIR', 'LANG', 'LC_ALL', 'PYTHONDONTWRITEBYTECODE', 'PYTHONNOUSERSITE', '__CF_USER_TEXT_ENCODING'}}
assert set(os.environ) <= expected
if '__CF_USER_TEXT_ENCODING' in os.environ:
    parts = os.environ['__CF_USER_TEXT_ENCODING'].split(':')
    assert len(parts) == 3 and int(parts[0], 16) == os.getuid()
    assert all(0 <= int(p, 16) <= 65535 for p in parts[1:])
p = pathlib.Path({str(marker)!r})
p.write_text('ok')
assert p.read_text() == 'ok'
assert os.read(0, 1) == b''
for name in [{str(sentinel)!r}, {str(link)!r}]:
    for operation in ('read', 'write'):
        try:
            p = pathlib.Path(name)
            p.read_text() if operation == 'read' else p.write_text('forbidden')
        except OSError as exc:
            assert exc.errno in (errno.EPERM, errno.EACCES), str(exc)
        else:
            raise AssertionError('file boundary not enforced')
with socket.socket() as client:
    client.settimeout(1)
    try:
        client.connect(('127.0.0.1', {listener.getsockname()[1]}))
    except OSError as exc:
        assert exc.errno in (errno.EPERM, errno.EACCES), str(exc)
    else:
        raise AssertionError('network not denied')
print('probe-ok')
'''
                result = self.execute(['-c', source], timeout=8, isolated=True)
                try:
                    connection, _ = listener.accept()
                except BlockingIOError:
                    accepted = False
                else:
                    connection.close()
                    accepted = True
            if (result['returncode'] != 0 or result['timed_out'] or result['cancelled']
                    or result['stdout'].strip() != 'probe-ok' or accepted
                    or sentinel.read_text() != 'synthetic sandbox probe'):
                raise SandboxError('Seatbelt runtime probe failed: ' + result['stderr'][:2000])
            return {'available': True, 'backend': 'macos-seatbelt', 'reason': 'Runtime probe passed',
                    'checks': ['python', 'workspace_read_write', 'clean_environment', 'stdin_devnull',
                               'outside_read_write_denied', 'symlink_read_write_denied', 'network_denied']}
        finally:
            link.unlink(missing_ok=True)
            marker.unlink(missing_ok=True)
            sentinel.unlink(missing_ok=True)
