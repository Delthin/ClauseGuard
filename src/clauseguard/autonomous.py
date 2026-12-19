"""Framework-independent tools and evidence for three fixed local demo cases.

No scanner, patch recipe, model call, repository installer or host import of
workspace code lives here. Findings and source/test changes are supplied by the
caller. Only actual differences and trusted, sandboxed checks determine status.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import difflib
import hashlib
import inspect
import json
import os
from pathlib import Path
import stat
import tempfile
import threading
from uuid import uuid4

from clauseguard_evidence.core import only_added_tests

from .paired import compare_tests, clause_coverage
from .sandbox import OUTPUT_LIMIT, SandboxError, SeatbeltSandbox, _safe_directory, sandbox_status
from .inputs import SOURCE_BYTES, SOURCE_FILE_BYTES, SOURCE_DEPTH, DEFAULT_BUNDLE, HTML_BOUNDARY, html_form_checks, load_bundle


_LIMITATIONS = [HTML_BOUNDARY,
    '宿主独立检查与模型自测分别记录；有限检查不替代完整业务审查。',
    '执行限于单次源码副本与已提供的 Python 标准库，无依赖安装或网络访问。',
    '受控进程组会回收，当前环境没有完整的 CPU、内存与磁盘配额。',
    '法规适用性由部署、义务主体及补充材料决定。',
]


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _patch(path: str, before: bytes, after: bytes) -> str:
    try:
        old, new = before.decode('utf-8'), after.decode('utf-8')
    except UnicodeDecodeError:
        return f'Binary change {path}: sha256 {_hash(before)} -> {_hash(after)}\n'
    lines = list(difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True),
                                    fromfile='a/' + path, tofile='b/' + path))
    # Explicitly retain the last-line newline distinction in unified diff artifacts.
    return ''.join(line if line.endswith('\n') else line + '\n\\ No newline at end of file\n' for line in lines)


def _not_run() -> dict:
    return {'status': 'not_run', 'checks_total': 0, 'checks_passed': 0, 'checks': []}


def _ok(command: dict) -> bool:
    return command['returncode'] == 0 and not command['timed_out'] and not command.get('cancelled', False)


class AutonomousWorkspace:
    def __init__(self, case_id: str, output_dir: Path, *, bundle: dict | None = None):
        bundle = bundle or load_bundle(DEFAULT_BUNDLE)
        if case_id != bundle['case']['id']:
            raise ValueError('Unknown reviewed input')
        self.bundle = bundle
        self.source_review = bundle['verification']['profile'] == 'source-review'
        self.execution_enabled = not self.source_review or bool(bundle['verification'].get('project_test'))
        self.file_limit = 512 * 1024 if self.execution_enabled else SOURCE_FILE_BYTES
        self.workspace_limit = 8 * 1024 * 1024 if self.execution_enabled else SOURCE_BYTES + SOURCE_FILE_BYTES
        self.entry_limit = 2048 if self.execution_enabled else 32000
        self.depth_limit = 12 if self.execution_enabled else SOURCE_DEPTH
        self.case = copy.deepcopy(bundle['case'])
        self.standard = copy.deepcopy(bundle['standard'])
        self.boundary = bundle["standard"].get("assessment_plan",{}).get("boundary",HTML_BOUNDARY)
        self.limitations = [self.boundary,*_LIMITATIONS[1:]]
        self.case_id = case_id
        self.output_dir = _safe_directory(Path(output_dir))
        self.workspace = self.output_dir / 'workspace'
        self._baseline: dict[str, bytes] = {}
        self._protected: list[str] = []
        self._prepared = False
        self._sandbox: SeatbeltSandbox | None = None
        self._independent_runner: SeatbeltSandbox | None = None
        self._lock = threading.RLock()
        self._cancelled = threading.Event()
        self._commands: list[dict] = []
        self._findings: list[dict] = []
        self._clause_assessments: dict[str, dict] = {}
        self._inspected_paths: set[str] = set()
        self._browser_runner = None
        self._integrity_violations: set[str] = set()
        self._before = _not_run()
        self._after = _not_run()
        self._regression = {'status': 'not_run', 'stale': False, 'executor': 'host'}
        self._final_digest: str | None = None
        self._final_command_count: int | None = None
        self._sandbox_info = sandbox_status() if self.execution_enabled else {'backend':'none','available':False,'reason':'静态源码审查未授权执行项目代码'}
        self._provenance: dict = {}

    def cancel(self) -> None:
        """Main must call this when cancelling a to_thread tool invocation."""
        self._cancelled.set()
        if self._sandbox is not None:
            self._sandbox.cancel()
        runner = self._independent_runner
        if runner is not None:
            runner.cancel()
        if self._browser_runner is not None:
            self._browser_runner.cancel()

    def _require_prepared(self) -> None:
        if not self._prepared:
            raise ValueError('Call prepare() successfully before using workspace tools')

    def _path(self, relative: str, *, directory: bool = False) -> Path:
        if not isinstance(relative, str) or not relative or '\x00' in relative or '\\' in relative:
            raise ValueError('Expected a literal relative workspace path')
        path = Path(relative)
        if path.is_absolute() or '..' in path.parts or len(path.parts) > self.depth_limit:
            raise ValueError('Absolute paths, traversal and excessive depth are forbidden')
        if relative == '.' and directory:
            parts = ()
        else:
            parts = path.parts
            if not parts:
                raise ValueError('A file path is required')
        current = self.workspace
        if current.is_symlink() or not current.is_dir():
            raise ValueError('Workspace root is not an ordinary directory')
        for index, part in enumerate(parts):
            current = current / part
            try:
                info = current.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(info.st_mode):
                raise ValueError('Symlink paths are forbidden')
            if stat.S_ISREG(info.st_mode):
                if info.st_nlink != 1:
                    raise ValueError('Hardlinked files are forbidden')
                if index != len(parts) - 1 or directory:
                    raise ValueError('Expected directory')
            elif not stat.S_ISDIR(info.st_mode):
                raise ValueError('Special files are forbidden')
        return current

    def _bytes(self, path: Path) -> bytes:
        # lstat + O_NOFOLLOW protects the final component. All tool operations are
        # serialized with command execution; detached hostile writers are outside
        # this reviewed-input demo's stated boundary.
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(path, flags)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError('Only ordinary, non-hardlinked files are readable')
            data = stream.read(self.file_limit + 1)
        if len(data) > self.file_limit:
            raise ValueError('File exceeds bounded read limit')
        return data

    def _snapshot(self) -> tuple[dict[str, bytes], list[str]]:
        files: dict[str, bytes] = {}
        errors: list[str] = []
        total = 0
        entries = 0

        def visit(directory: Path, depth: int) -> None:
            nonlocal total, entries
            if depth > self.depth_limit:
                errors.append('Workspace exceeds depth limit')
                return
            # scandir is consumed incrementally, never an unbounded rglob/list.
            with os.scandir(directory) as listing:
                for entry in listing:
                    entries += 1
                    if entries > self.entry_limit:
                        errors.append('Workspace exceeds entry limit; evidence incomplete')
                        return
                    path = Path(entry.path)
                    relative = path.relative_to(self.workspace).as_posix()
                    try:
                        self._path(relative)
                        if entry.is_dir(follow_symlinks=False):
                            visit(path, depth + 1)
                        else:
                            data = self._bytes(path)
                            total += len(data)
                            if total > self.workspace_limit:
                                errors.append('Workspace exceeds total byte limit; evidence incomplete')
                                return
                            files[relative] = data
                    except (OSError, ValueError) as exc:
                        errors.append(f'{relative}: {exc}')
                    if entries > self.entry_limit or total > self.workspace_limit:
                        return
        try:
            self._path('.', directory=True)
            visit(self.workspace, 0)
        except (OSError, ValueError) as exc:
            errors.append(str(exc))
        return files, errors

    def _integrity(self, files: dict[str, bytes], errors: list[str]) -> list[str]:
        for path in self._protected:
            if files.get(path) != self._baseline[path]:
                self._integrity_violations.add(path)
        if 'standard.json' in files:
            self._integrity_violations.add('standard.json (reserved virtual input)')
        return list(errors) + [f'Protected input changed: {p}' for p in sorted(self._integrity_violations)]

    @staticmethod
    def _digest(files: dict[str, bytes], errors: list[str]) -> str:
        return _hash(json.dumps({'files': {p: _hash(v) for p, v in sorted(files.items())},
                                 'errors': errors}, sort_keys=True).encode())

    def prepare(self) -> dict:
        with self._lock:
            if self._prepared or self.workspace.exists():
                raise ValueError('prepare() requires a fresh output directory')
            if self._cancelled.is_set():
                raise SandboxError('Task was cancelled')
            case = self.bundle
            self._provenance = copy.deepcopy(case['repository'])
            fixture_root = case['root']
            for relative, expected in case['files'].items():
                rel = Path(relative)
                if rel.is_absolute() or '..' in rel.parts:
                    raise ValueError('Invalid fixture path')
                source = fixture_root / rel
                if any(p.is_symlink() for p in [source, *source.parents]):
                    raise ValueError('Fixture symlinks are forbidden')
                data = self._bytes(source)
                if _hash(data) != expected:
                    raise ValueError('Reviewed fixture hash mismatch: ' + relative)
                self._baseline[relative] = data
            self._protected = list(case['protected_tests'])
            _safe_directory(self.output_dir)
            self.output_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.workspace.mkdir()
            baseline_dir = self.output_dir / 'baseline'
            baseline_dir.mkdir()  # exclusive: never overwrite another run's evidence
            for relative, data in self._baseline.items():
                for root in (self.workspace, baseline_dir):
                    dest = root / relative
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(data)
            if self.execution_enabled:
                self._sandbox = SeatbeltSandbox(self.workspace)
                self._sandbox_info = self._sandbox.probe()
            self._before = self._independent(self._baseline)
            if self._before['status'] == 'error':
                raise SandboxError('Independent baseline execution failed: ' + self._before.get('error', 'unknown'))
            self._prepared = True
            self._persist_baseline()
            return {'case': copy.deepcopy(self.case), 'workspace': 'workspace',
                    'files': sorted([*self._baseline, 'standard.json']),
                    'inputs': [{'file': p, 'sha256': _hash(data), 'read_only': p in self._protected}
                               for p, data in sorted(self._baseline.items())],
                    'standard': {'file': 'standard.json', 'name': self.standard['name'],
                                 'version': self.standard['version'], 'read_only': True},
                    'source': copy.deepcopy(self._provenance), 'sandbox': copy.deepcopy(self._sandbox_info),
                    'limits': {'command_timeout_s': 60, 'command_output_bytes': OUTPUT_LIMIT,
                               'file_bytes': self.file_limit, 'workspace_bytes': self.workspace_limit,
                               'workspace_entries': self.entry_limit},
                    'limitations': list(self.limitations)}

    def _write_artifact(self, name: str, content: str) -> None:
        _safe_directory(self.output_dir)
        path = self.output_dir / name
        if path.is_symlink():
            raise ValueError('Artifact symlinks are forbidden')
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError('Artifacts must be ordinary, non-hardlinked files')
            stream.truncate(0)
            stream.write(content.encode('utf-8'))

    def _persist_baseline(self) -> None:
        self._write_artifact('baseline-manifest.json', json.dumps({
            'case_id': self.case_id, 'files': {p: _hash(b) for p, b in self._baseline.items()},
            'protected_tests': self._protected, 'source': self._provenance,
        }, ensure_ascii=False, indent=2) + '\n')

    def restore(self, directory: Path, report: dict) -> None:
        """Continue a saved source review in a fresh disposable workspace."""
        with self._lock:
            self._require_prepared()
            baseline = {path: _hash(data) for path, data in self._baseline.items()}
            if (not self.source_review or report.get("case_id") != self.case_id
                    or report.get("standard") != self.standard
                    or report.get("repository", {}).get("baseline_sha256") != baseline):
                raise ValueError("续跑必须使用相同的确认源码与条款")
            expected = dict(baseline)
            for change in report.get("changes", []):
                if change["after_sha256"] is None:
                    expected.pop(change["file"], None)
                else:
                    expected[change["file"]] = change["after_sha256"]
            destination = self.workspace
            try:
                self.workspace = _safe_directory(directory / "workspace")
                files, errors = self._snapshot()
            finally:
                self.workspace = destination
            if errors or {path: _hash(data) for path, data in files.items()} != expected:
                raise ValueError("保存的工作区与报告不一致，不能续跑")
            if any(files.get(path) != self._baseline[path] for path in self._protected):
                raise ValueError("原有测试已改变，不能续跑")
            for path in self._baseline.keys() - files.keys():
                self._path(path).unlink()
            for path, data in files.items():
                target = self._path(path)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            self._commands = copy.deepcopy(report.get("commands", []))
            self._findings = []
            for finding in report.get("findings", []):
                item = {key: copy.deepcopy(finding[key]) for key in (
                    "id", "requirement_id", "title", "severity", "file", "line_start",
                    "line_end", "command_ids", "evidence")}
                item["remediation_summary"] = finding["remediation"]["summary"]
                if finding["remediation"].get("disposition"):
                    item["disposition"] = {k: copy.deepcopy(finding["remediation"]["disposition"][k]) for k in ("status", "reason", "files")}
                self._findings.append(item)
            self._clause_assessments = {item["requirement_id"]: copy.deepcopy(item)
                for item in report.get("clause_assessments", [])}
            self._inspected_paths = set(report["repository"].get("reviewed_paths", []))
            self._before = copy.deepcopy(report["independent"]["before"])
            self._after = copy.deepcopy(report["independent"]["after"])
            self._regression = copy.deepcopy(report["verification"]["final_regression"])
            if not report["verification"].get("stale", True):
                self._final_digest = self._digest(files, [])
                self._final_command_count = len(self._commands)

    def list_files(self, path: str = '.', offset: int = 0) -> dict:
        with self._lock:
            self._require_prepared()
            root = self._path(path, directory=True)
            if not root.is_dir():
                raise ValueError('Directory does not exist')
            files, errors = self._snapshot()
            if errors:
                raise ValueError('; '.join(errors)[:OUTPUT_LIMIT])
            prefix = '' if root == self.workspace else root.relative_to(self.workspace).as_posix() + '/'
            names = sorted(p for p in files if p.startswith(prefix))
            if root == self.workspace:
                names.append('standard.json')
            if type(offset) is not int or not 0 <= offset <= len(names):
                raise ValueError('Invalid file offset')
            page, remaining = [], OUTPUT_LIMIT - 1024
            for name in sorted(names)[offset:]:
                remaining -= len(json.dumps(name)) + 2
                if remaining < 0:
                    break
                page.append(name)
            result = {'path': path, 'files': page, 'virtual_read_only': ['standard.json']}
            if offset or len(page) < len(names):
                end = offset + len(page)
                result.update(total=len(names), next_offset=end if end < len(names) else None)
            return result

    def _standard_source(self) -> str:
        view = copy.deepcopy(self.standard)
        if view.get("document"):
            view["document"].pop("requirements", None)
            view["review_requirements"] = [
                {key: value for key, value in item.items()
                 if key not in {"text", "version", "source_url", "document_title"}}
                for item in view.get("review_requirements", [])
            ]
        return json.dumps(view, ensure_ascii=False, indent=2) + "\n"

    def _read_page(self, text: str, path: str, offset: int, limit: int, column: int) -> dict:
        if (type(offset) is not int or offset < 1 or type(limit) is not int or not 1 <= limit <= 1024
                or type(column) is not int or column < 0):
            raise ValueError("offset >= 1, 1 <= limit <= 1024 and column >= 0 required")
        lines = text.splitlines()
        if column and (offset > len(lines) or column >= len(lines[offset - 1])):
            raise ValueError("column must point inside the requested line")
        result, content, used = [], [], 0
        number, start = offset, column
        while number <= len(lines) and len(result) < limit:
            line = lines[number - 1]
            prefix = f"{number}: " if not start else f"{number}:{start}: "
            budget = OUTPUT_LIMIT - 1024 - used - len(prefix.encode()) - 1
            if budget < 4: break
            remaining = line[start:]
            fragment = remaining.encode()[:budget].decode("utf-8", errors="ignore")
            end = start + len(fragment)
            result.append({"line": number, "text": fragment, "column": start,
                           "end_column": end, "line_length": len(line)})
            rendered = prefix + fragment + "\n"
            content.append(rendered); used += len(rendered.encode())
            if end < len(line):
                start = end
                break
            number += 1; start = 0
        return {"path": path, "offset": offset, "column": column, "total_lines": len(lines),
                "lines": result, "content": "".join(content), "truncated": number <= len(lines),
                "next_offset": number if number <= len(lines) else None, "next_column": start}

    def read_file(self, path: str, offset: int = 1, limit: int = 512, column: int = 0) -> dict:
        with self._lock:
            self._require_prepared()
            canonical = self._path(path).relative_to(self.workspace).as_posix()
            text = (self._standard_source() if canonical == "standard.json"
                    else self._bytes(self._path(path)).decode("utf-8"))
            return self._read_page(text, canonical, offset, limit, column)

    def read_baseline(self, path: str, offset: int = 1, limit: int = 512, column: int = 0) -> dict:
        """Read immutable original bytes even if the workspace file changed."""
        with self._lock:
            self._require_prepared()
            if path not in self._baseline:
                raise ValueError("Expected an exact original source path")
            return {**self._read_page(self._baseline[path].decode("utf-8"), path, offset, limit, column),
                    "version": "baseline"}


    def search_text(self, query: str, path: str = '.') -> dict:
        with self._lock:
            self._require_prepared()
            if not isinstance(query, str) or not query or len(query.encode()) > 1024:
                raise ValueError('Expected nonempty literal query of at most 1024 bytes')
            target = self._path(path, directory=path == '.')
            files, errors = self._snapshot()
            if errors:
                raise ValueError('; '.join(errors)[:OUTPUT_LIMIT])
            files['standard.json'] = self._standard_source().encode()
            relative = target.relative_to(self.workspace).as_posix()
            prefix = relative + '/'
            matches = []
            used = 0
            for name, data in sorted(files.items()):
                if relative != '.' and name != relative and not name.startswith(prefix):
                    continue
                try:
                    lines = data.decode('utf-8').splitlines()
                except UnicodeDecodeError:
                    continue
                for number, line in enumerate(lines, 1):
                    if query not in line:
                        continue
                    match = {'file': name, 'line': number, 'text': line}
                    size = len(json.dumps(match, ensure_ascii=False).encode())
                    if len(matches) >= 100 or used + size > OUTPUT_LIMIT - 1024:
                        return {'matches': matches, 'truncated': True}
                    matches.append(match)
                    used += size
            return {'matches': matches, 'truncated': False}

    def write_file(self, path: str, content: str) -> dict:
        with self._lock:
            self._require_prepared()
            if not isinstance(content, str) or len(content.encode()) > OUTPUT_LIMIT:
                raise ValueError('Expected UTF-8 text of at most 32 KiB')
            return self._write_text(path, content)

    def _write_text(self, path: str, content: str) -> dict:
        with self._lock:
            if len(content.encode()) > self.file_limit:
                raise ValueError("Replacement exceeds the workspace file limit")
            dest = self._path(path)
            relative = dest.relative_to(self.workspace).as_posix()
            if relative == 'standard.json' or relative in self._protected:
                raise ValueError('Standard and original tests are read-only in file tools')
            if self.source_review and not self._findings:
                raise ValueError('本轮没有有依据的发现，静态审查保持源码不变；不能补造未纳入快照的文件或测试')
            before = self._bytes(dest) if dest.exists() else b''
            dest.parent.mkdir(parents=True, exist_ok=True)
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_NONBLOCK
            fd = os.open(dest, flags, 0o600)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(content.encode())
            self._final_digest = None
            files, errors = self._snapshot()
            self._integrity(files, errors)
            patch = _patch(relative, before, content.encode())
            return {'file': relative, 'changed': before != content.encode(),
                    'patch': patch.encode()[:OUTPUT_LIMIT - 1024].decode('utf-8', errors='ignore'),
                    'patch_truncated': len(patch.encode()) > OUTPUT_LIMIT - 1024,
                    'changed_files': [c['file'] for c in self._changes(files)]}

    def replace_text(self, path: str, old_text: str, new_text: str) -> dict:
        with self._lock:
            self._require_prepared()
            if not isinstance(old_text, str) or not old_text or not isinstance(new_text, str):
                raise ValueError('Expected nonempty old_text and string new_text')
            text = self._bytes(self._path(path)).decode('utf-8')
            if text.count(old_text) != 1:
                raise ValueError('old_text must match exactly once')
            if max(len(old_text.encode()), len(new_text.encode())) > OUTPUT_LIMIT:
                raise ValueError('Replacement arguments must each fit 32 KiB')
            return self._write_text(path, text.replace(old_text, new_text, 1))

    def run_command(self, arguments: list[str], runtime: str = "python") -> dict:
        with self._lock:
            self._require_prepared()
            if not self.execution_enabled:raise ValueError('本轮只授权静态审查；请配置项目测试并重新确认后执行')
            files, errors = self._snapshot()
            self._integrity(files, errors)
            if errors:
                raise ValueError('Unsafe or oversized workspace: ' + '; '.join(errors)[:2000])
            self._final_digest = None
            result = self._sandbox.execute(arguments, runtime=runtime)
            self._commands.append(copy.deepcopy(result))
            files, errors = self._snapshot()
            self._integrity(files, errors)
            return copy.deepcopy(result)

    def record_finding(self, finding: dict) -> dict:
        with self._lock:
            self._require_prepared()
            required = {'requirement_id', 'title', 'severity', 'file', 'line_start', 'line_end',
                        'explanation', 'remediation'}
            if not isinstance(finding, dict) or not required <= finding.keys() or set(finding) - required - {'command_ids'}:
                raise ValueError('Finding must contain only the declared evidence fields')
            requirements = self.standard.get('review_requirements',[]) if self.source_review else self.standard['requirements']
            if finding['requirement_id'] not in {r['id'] for r in requirements}:
                raise ValueError('Unknown standard requirement_id')
            if self.bundle['verification']['profile']=='web-accessibility':
                observed=[c for c in self._before['checks'] if c.get('rule_id')==finding['requirement_id'] and c.get('status')=='fail']
                if not observed:raise ValueError('Automatic findings must reference an actual failed host browser rule; use clause assessment for other observations')
                pages={c['file'] for c in observed}
                resources={p for page in self._before['browser']['pages'] if page['file'] in pages for p in page.get('loaded_resources',[])}
                if finding['file'] not in pages|resources:raise ValueError('Finding source must belong to the observed page or a resource it actually loaded')
            elif not self.source_review and finding['file'] not in self.bundle['verification']['targets']:
                raise ValueError('Static form findings must cite an assessed HTML page')
            if finding['severity'] not in ('critical', 'high', 'medium', 'low', 'info'):
                raise ValueError('Invalid severity')
            for field in ('title', 'file', 'explanation', 'remediation'):
                if not isinstance(finding[field], str) or not finding[field].strip() or len(finding[field].encode()) > 8000:
                    raise ValueError('Expected bounded nonempty text: ' + field)
            path = finding['file']
            # Baseline is authoritative even when the current file was deleted or renamed.
            if path not in self._baseline:
                raise ValueError('Findings must cite an exact original source path')
            start, end = finding['line_start'], finding['line_end']
            source = self._baseline[path].decode('utf-8').splitlines()
            if type(start) is not int or type(end) is not int or not 1 <= start <= end <= len(source):
                raise ValueError('Invalid original source line range')
            ids = finding.get('command_ids', [])
            known = {c['id'] for c in self._commands}
            if not isinstance(ids, list) or any(not isinstance(i, str) or i not in known for i in ids):
                raise ValueError('command_ids must reference actual Agent command records')
            item = copy.deepcopy(finding)
            item['id'] = f'CG-{len(self._findings) + 1:03d}'
            item['command_ids'] = list(dict.fromkeys(ids))
            item['evidence'] = {'snippet': '\n'.join(source[start - 1:end]),
                                'source_sha256': _hash(self._baseline[path]),
                                'flow': [], 'explanation': item.pop('explanation')}
            item['remediation_summary'] = item.pop('remediation')
            self._findings.append(item)
            return {'id': item['id'], 'recorded': True, 'evidence': copy.deepcopy(item['evidence']),
                    'verification': 'host-derived only; no verification claim accepted'}

    def record_disposition(self, finding_id: str, status: str, summary: str, changed_files: list[str]) -> dict:
        with self._lock:
            self._require_prepared()
            item = next((f for f in self._findings if f["id"] == finding_id), None)
            if item is None or status not in {"addressed", "retained", "needs_decision"}:
                raise ValueError("Expected a real finding and addressed, retained or needs_decision")
            if not isinstance(summary, str) or not summary.strip() or len(summary.encode()) > 4000:
                raise ValueError("Provide a bounded disposition reason")
            if not isinstance(changed_files, list) or any(not isinstance(p, str) for p in changed_files) or len(set(changed_files)) != len(changed_files):
                raise ValueError("changed_files must be unique source paths")
            files, errors = self._snapshot()
            if errors: raise ValueError("Workspace evidence is incomplete")
            changes = {c["file"]: c for c in self._changes(files)}
            if any(p not in changes for p in changed_files) or (status == "addressed" and not changed_files):
                raise ValueError("An addressed finding must link actual changed files")
            item["disposition"] = {"status": status, "reason": summary.strip(),
                "files": {p: changes[p]["after_sha256"] for p in changed_files}}
            return {"finding_id": finding_id, **copy.deepcopy(item["disposition"])}

    def record_clause_assessment(self, requirement_id: str, applicability: str, summary: str, sources: list[dict], missing_evidence: list[str]) -> dict:
        with self._lock:
            self._require_prepared()
            if requirement_id not in {r['id'] for r in self.standard.get('review_requirements',[])}:
                raise ValueError('Unknown imported requirement')
            if applicability not in {'applicable','not_applicable','needs_context'} or not isinstance(summary,str) or not summary.strip() or len(summary.encode())>8000:
                raise ValueError('Invalid applicability or summary')
            if not isinstance(sources,list) or len(sources)>16 or not isinstance(missing_evidence,list) or len(missing_evidence)>16:
                raise ValueError('Clause evidence must be bounded lists')
            references=[]
            for source in sources:
                if not isinstance(source,dict) or set(source)!={'file','line_start','line_end'} or source['file'] not in self._baseline:
                    raise ValueError('Clause evidence must cite original snapshot paths')
                text=self._baseline[source['file']].decode('utf-8').splitlines();start,end=source['line_start'],source['line_end']
                if type(start) is not int or type(end) is not int or not 1<=start<=end<=len(text) or end-start>160:
                    raise ValueError('Invalid clause source span')
                references.append({**source,'source_sha256':_hash(self._baseline[source['file']]),'snippet':'\n'.join(text[start-1:end])})
            if any(not isinstance(item,str) or not item.strip() or len(item.encode())>2000 for item in missing_evidence):raise ValueError('Missing evidence must be specific text')
            if not references and not missing_evidence:raise ValueError('Provide actual source evidence or identify concrete missing evidence')
            value={'requirement_id':requirement_id,'applicability':applicability,'summary':summary.strip(),'sources':references,
                'missing_evidence':missing_evidence,'status':'human_review_required'}
            self._clause_assessments[requirement_id]=value;return copy.deepcopy(value)

    def _browser_independent(self, files: dict[str,bytes]) -> dict:
        from .browser import BrowserAcceptance
        with tempfile.TemporaryDirectory(prefix='web-acceptance-',dir=self.output_dir) as temporary:
            root=Path(temporary)
            for name,data in files.items():
                target=root/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(data)
            runner=BrowserAcceptance();self._browser_runner=runner
            try:
                if self._cancelled.is_set():runner.cancel()
                observation=runner.inspect(root,list(self.bundle['verification']['targets']),[r['id'] for r in self.standard['requirements']])
            except (SandboxError,ValueError,OSError) as exc:
                return {**_not_run(),'status':'error','error':str(exc)}
            finally:self._browser_runner=None
            prior={p['file']:p.get('signature') for p in self._before.get('browser',{}).get('pages',[])}
            for page in observation['pages']:
                old=prior.get(page['file']);current=page.get('signature')
                if old and current:
                    text=iter(''.join(current['text'].split()))
                    text_ok=all(any(c==expected for c in text) for expected in ''.join(old['text'].split()))
                    nodes=iter(current['nodes']);nodes_ok=all(any(node==expected for node in nodes) for expected in old['nodes'])
                    observation['checks'].append({'name':page['file']+':original_behavior','file':page['file'],'kind':'regression','status':'pass' if text_ok and nodes_ok else 'fail',
                        'details':'保留原有可见内容、表单提交属性、控件值、链接与图像来源。'})
            checks=observation['checks'];status='passed' if checks and all(c['status']=='pass' for c in checks) else ('needs_review' if any(c['status'] in {'needs_review','error'} for c in checks) else 'failed')
            command={'id':'cmd-'+uuid4().hex,'arguments':['browser','axe-core'], 'runtime':'browser', 'returncode':0 if status!='error' else 1,
                'stdout':json.dumps({'checks':checks,'pages':observation['pages']},ensure_ascii=False),'stderr':'','truncated':False,'timed_out':False,'cancelled':False,
                'purpose':'host browser acceptance','duration_s':observation['duration_s']}
            return {'status':status,'checks_total':len(checks),'checks_passed':sum(c['status']=='pass' for c in checks),'checks':checks,'browser':observation,'command':command}

    def _changes(self, files: dict[str, bytes]) -> list[dict]:
        return [{'file': path, 'patch': _patch(path, self._baseline.get(path, b''), files.get(path, b'')),
                 'before_sha256': _hash(self._baseline[path]) if path in self._baseline else None,
                 'after_sha256': _hash(files[path]) if path in files else None}
                for path in sorted(set(self._baseline) | set(files))
                if self._baseline.get(path) != files.get(path)]

    def _independent(self, files: dict[str, bytes]) -> dict:
        """Snapshot and verify in a different sandbox, never import model code here.

        Trusted harness and cases travel over a private stdin pipe. -I prevents
        workspace json/unittest/sitecustomize shadowing; trusted stdlib is loaded
        before adding the snapshot to sys.path. Original tests are also run here.
        """
        if self._cancelled.is_set():
            return {**_not_run(), 'status': 'error', 'error': 'Task cancelled'}
        if self.source_review:
            return {**_not_run(), 'reason':'本轮按原文与源码独立复核；没有预设的自动条款判定器'}
        if self.bundle['verification']['profile'] == 'web-accessibility':
            return self._browser_independent(files)
        token = 'CG-INDEPENDENT-' + uuid4().hex
        targets = self.bundle['verification']['targets']
        baseline = {p: self._baseline[p].decode('utf-8') for p in targets}
        source = chr(10).join([
            'import json', 'from pathlib import Path', inspect.getsource(html_form_checks),
            f'before = {baseline!r}',
            f'after = {{p: Path(p).read_text() for p in {list(targets)!r} if Path(p).is_file()}}',
            f'checks = html_form_checks(before, after, {targets!r})',
            f'print({token!r} + json.dumps(checks, ensure_ascii=False))'])
        with tempfile.TemporaryDirectory(prefix='independent-', dir=self.output_dir) as directory:
            snapshot = Path(directory) / 'workspace'
            snapshot.mkdir()
            for relative, data in files.items():
                dest = snapshot / relative
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
            runner = SeatbeltSandbox(snapshot)
            # Publish before checking the event, closing the cancellation gap
            # between snapshot creation and starting the private subprocess.
            self._independent_runner = runner
            try:
                if self._cancelled.is_set():
                    runner.cancel()
                command = runner.execute(['-c', 'import sys; exec(compile(sys.stdin.buffer.read(), "<independent>", "exec"))'],
                                         trusted_input=source.encode(), isolated=True)
            except (SandboxError, OSError) as exc:
                return {**_not_run(), 'status': 'error', 'error': str(exc),
                        'cancelled': self._cancelled.is_set()}
            finally:
                self._independent_runner = None
        public_command = {k: v for k, v in command.items() if k != 'arguments'}
        public_command['purpose'] = 'host-owned independent checks (not Agent self-tests)'
        try:
            if not _ok(command) or command['truncated']:
                raise ValueError('Independent process failed, cancelled, timed out or truncated')
            position = command['stdout'].rfind(token)
            if position < 0:
                raise ValueError('Independent result marker missing')
            checks = json.loads(command['stdout'][position + len(token):].strip())
            if not isinstance(checks, list) or not checks:
                raise ValueError('Invalid independent result')
        except (ValueError, TypeError) as exc:
            return {**_not_run(), 'status': 'error', 'error': str(exc), 'command': public_command}
        passed = sum(c['status'] == 'pass' for c in checks)
        # Do not leave a nonce/harness transcript in the report; expose actual outcomes.
        public_command['stdout'] = 'Independent checks completed; see checks array.'
        return {'status': 'passed' if passed == len(checks) else 'failed',
                'checks_total': len(checks), 'checks_passed': passed, 'checks': checks,
                'command': public_command}

    def finalize(self) -> dict:
        with self._lock:
            self._require_prepared()
            files, errors = self._snapshot()
            integrity = self._integrity(files, errors)
            if errors:
                self._after = {**_not_run(), 'status': 'error', 'error': '; '.join(errors)}
            else:
                self._after = self._independent(files)
            # Re-run discovery on the final workspace, not on the version from
            # the Agent's last command. Earlier failed attempts remain evidence
            # but do not veto a subsequently repaired version. -I loads trusted
            # stdlib unittest; discovery adds the workspace for test imports.
            self._regression = {'status': 'not_run', 'stale': False, 'executor': 'host',
                                'workspace_sha256': self._digest(files, errors)}
            if (not self.source_review and not errors and not self._cancelled.is_set()
                    and (not self.bundle['verification'].get('project_test') or any(Path(p).name.startswith('test') and p.endswith('.py') for p in files))):
                try:
                    test_files = sorted(p for p in files if Path(p).name.startswith('test') and p.endswith('.py'))
                    source = chr(10).join([
                        'import importlib.util, pathlib, sys, unittest',
                        'sys.path.insert(0, str(pathlib.Path.cwd()))',
                        f'paths = {test_files!r}',
                        'suite = unittest.TestSuite()',
                        'for index, path in enumerate(paths):',
                        '    sys.path.insert(0, str(pathlib.Path(path).parent.resolve()))',
                        '    name = "_cg_test_" + str(index)',
                        '    spec = importlib.util.spec_from_file_location(name, path)',
                        '    module = importlib.util.module_from_spec(spec)',
                        '    sys.modules[name] = module',
                        '    spec.loader.exec_module(module)',
                        '    suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(module))',
                        'result = unittest.TextTestRunner(verbosity=2).run(suite)',
                        'sys.exit(0 if result.testsRun and result.wasSuccessful() and not result.skipped else 1)'])
                    arguments = ['-c', source]
                    command = self._sandbox.execute(arguments, isolated=True)
                    self._regression.update(
                        status='passed' if (_ok(command) and not command['truncated']
                                            and 'Ran 0 tests' not in command['stderr']) else 'failed',
                        command={**command, 'purpose': 'host final regression (original and added tests)'})
                except (SandboxError, OSError) as exc:
                    self._regression.update(status='error', error=str(exc))
            spec = self.bundle['verification'].get('project_test')
            if spec and not errors and not self._cancelled.is_set():
                try:
                    arguments=list(spec['arguments'])
                    if spec['runtime']=='node' and len(arguments)>1:
                        import re
                        added=[p for p in sorted(files) if p not in self._baseline and Path(p).suffix in {'.js','.mjs','.cjs'} and re.search(r'(^|[./_-])(test|spec)(s?[./_-]|$)',p)]
                        arguments.extend(p for p in added if p not in arguments)
                    project_command = self._sandbox.execute(arguments, runtime=spec['runtime'])
                    if spec['runtime'] == 'node':
                        import re
                        count = re.search(r'(?:^|\n)# tests (\d+)', project_command['stdout'])
                        passed=re.search(r'(?:^|\n)# pass (\d+)',project_command['stdout'])
                        skipped=re.search(r'(?:^|\n)# skipped (\d+)',project_command['stdout'])
                        nonempty = bool(count and int(count[1])>0 and passed and int(passed[1])>0 and (not skipped or int(skipped[1])==0))
                    else:
                        import re
                        count=re.search(r'Ran (\d+) tests?',project_command['stderr'])
                        nonempty=bool(count and int(count[1])>0 and not re.search(r'skipped=([1-9]\d*)',project_command['stderr']))
                    self._regression['project_command'] = {**project_command, 'purpose':'host project regression (user-confirmed command)'}
                    if not _ok(project_command) or project_command['truncated'] or not nonempty:
                        self._regression['status'] = 'failed'
                    elif self._regression['status'] == 'not_run':
                        self._regression.update(status='passed',python_status='not_applicable')
                except (SandboxError, OSError, ValueError) as exc:
                    self._regression.update(status='error', error='项目回归：' + str(exc))
            if self.source_review and spec and not errors and not integrity and not self._cancelled.is_set():
                try:
                    pairs = compare_tests(self.output_dir, self._baseline, files, spec["runtime"], self)
                    if pairs:
                        self._regression["paired"] = pairs
                        if pairs["after_passed"] != pairs["total"]:
                            self._regression.update(status="failed", error="新增测试在修复版仍有失败项")
                except (SandboxError, OSError, ValueError) as exc:
                    self._regression.update(status="error", error="新增测试复测：" + str(exc))
            self._final_digest = self._digest(files, errors)
            self._final_command_count = len(self._commands)
            current, current_errors = self._snapshot()
            integrity = self._integrity(current, current_errors)
            # A regression can itself write files. Neither acceptance nor that
            # command proves the resulting version until it has been checked.
            stale = self._final_digest != self._digest(current, current_errors)
            return self._verification(integrity, stale=stale)

    def _verification(self, integrity: list[str], *, stale: bool) -> dict:
        after = self._after
        status = ('failed' if integrity or self._cancelled.is_set() else
                  'not_run' if stale or after['status'] == 'not_run' else
                  'passed' if after['status'] == 'passed' else 'failed')
        regression = copy.deepcopy(self._regression)
        if stale:
            regression.update(status='not_run', stale=True)
            regression.pop("paired", None)
        return {'status': status, 'method': 'source-review' if self.source_review else 'automated',
                'integrity_status': 'failed' if integrity or self._cancelled.is_set() else 'passed',
                'execution_requested': self.execution_enabled,
                'checks_total': 0 if stale else after['checks_total'],
                'checks_passed': 0 if stale else after['checks_passed'], 'boundary': self.boundary,
                'log': 'Independent acceptance: ' + ('not_run (workspace changed)' if stale else after['status']),
                'original_tests_unchanged': not self._integrity_violations,
                'integrity_errors': integrity, 'stale': stale,
                'agent_self_tests': copy.deepcopy(self._commands),
                'final_regression': regression,
                'limitations': list(self.limitations)}

    def build_report(self) -> dict:
        with self._lock:
            self._require_prepared()
            files, errors = self._snapshot()
            integrity = self._integrity(files, errors)
            stale = (self._final_digest != self._digest(files, errors)
                     or self._final_command_count != len(self._commands))
            verification = self._verification(integrity, stale=stale)
            changes = self._changes(files)
            by_file = {c['file']: c for c in changes}
            after = _not_run() if stale else self._after
            before_checks = {c['name']: c for c in self._before['checks']}
            after_checks = {c['name']: c for c in after['checks']}
            tests = [{'name': name, 'kind': (after_checks.get(name) or before_checks[name])['kind'],
                      'before': before_checks.get(name, {}).get('status', 'not_run'),
                      'after': after_checks.get(name, {}).get('status', 'not_run'),
                      'details': 'Host independent check; ' + (after_checks.get(name) or before_checks[name])['details']}
                     for name in sorted(before_checks.keys() | after_checks.keys())]
            findings = []
            for stored in self._findings:
                item = copy.deepcopy(stored)
                disposition = item.pop('disposition', None)
                linked = disposition['files'] if disposition else {}
                current = bool(disposition) and all(path in by_file and by_file[path]['after_sha256'] == digest for path, digest in linked.items())
                if disposition: disposition['current'] = current
                patch = ''.join(by_file[path]['patch'] for path in linked if path in by_file) if current else ''
                applied = current and disposition['status'] == 'addressed' and bool(patch)
                # A global finite suite supports only this bounded task result, not
                # automatic semantic proof of each model-authored explanation.
                verified = (applied and verification['status'] == 'passed'
                            and verification['final_regression']['status'] == 'passed')
                requirements = self.standard.get('review_requirements',[]) if self.source_review else self.standard['requirements']
                requirement = next(r for r in requirements if r['id'] == item['requirement_id'])
                if self._provenance.get('commit') and self._provenance.get('url'):
                    source_url = f"{self._provenance['url']}/blob/{self._provenance['commit']}/{item['file']}"
                else:
                    source_url = f"local-snapshot://{self.case_id}/{item['file']}"
                item.update(status='verified' if verified else 'needs_review' if applied else 'detected',
                            cwe=requirement.get('cwe', ''), function='',
                            source_url=source_url + f"#L{item['line_start']}-L{item['line_end']}",
                            requirement=copy.deepcopy(requirement),
                            remediation={'summary': item.pop('remediation_summary'),
                                         'rationale': 'Agent-authored remediation; bounded host verification is separate.',
                                         'patch': patch, 'applied': applied,
                                         'changed_files': list(linked) if current else [], 'disposition': disposition,
                                         'limitations': [self.boundary]},
                            tests=copy.deepcopy(tests), limitations=[self.boundary])
                findings.append(item)
            for change in changes:
                change['finding_ids'] = [f['id'] for f in findings if change['file'] in f['remediation']['changed_files']]
            if (verification['status'] == 'failed'
                    or verification['final_regression']['status'] in ('failed', 'error')):
                outcome = 'failed'
            elif self.source_review:
                outcome = 'needs_review'
            elif (verification['status'] != 'passed'
                  or verification['final_regression']['status'] != 'passed'):
                outcome = 'needs_review'
            elif not findings:
                outcome = 'no_findings' if only_added_tests(changes) else 'needs_review'
            elif all(f['status'] == 'verified' for f in findings):
                outcome = 'verified'
            else:
                outcome = 'needs_review'
            report = {
                'schema_version': '2.0', 'title': '自主代码合规审查与修复报告',
                'generated_at': datetime.now(timezone.utc).isoformat(), 'case_id': self.case_id, 'outcome': outcome,
                'repository': {**copy.deepcopy(self._provenance), 'name': self.case['name'],
                               'url': self._provenance.get('url', ''),
                               'commit': self._provenance.get('commit'),
                               'files_in_snapshot': len(self._baseline), 'files_reviewed': len(self._inspected_paths),
                                'reviewed_paths': sorted(self._inspected_paths),
                               'baseline_sha256': {p: _hash(b) for p, b in self._baseline.items()}},
                'standard': copy.deepcopy(self.standard),
                'clause_assessments': copy.deepcopy(list(self._clause_assessments.values())),
                'evidence_needed': copy.deepcopy(self.standard.get('evidence_needed', [])),
                'input_profile': self.bundle['verification']['profile'],
                'scope': {'description': self.case['description'], 'included': sorted(self._baseline),
                          'excluded': ['未纳入快照或未实际读取的文件', '未选择的条款', '真实部署的法律适用性'],
                          'verification_boundary': self.boundary, 'assessed_pages':list(self.bundle['verification']['targets']),
                          'automatic_rules':[r['id'] for r in self.standard['requirements']]},
                'summary': {'findings': len(findings),
                            'patched': sum(f['remediation']['applied'] for f in findings),
                            'verified': sum(f['status'] == 'verified' for f in findings),
                            'manual_review': sum(f['status'] != 'verified' for f in findings),
                             'clauses_pending': len(self.standard.get('review_requirements',[])),
                             'clauses_missing_evidence': sum(bool(a['missing_evidence']) for a in self._clause_assessments.values())},
                'findings': findings, 'verification': verification, 'changes': changes,
                'commands': copy.deepcopy(self._commands),
                'independent': {'before': copy.deepcopy(self._before), 'after': copy.deepcopy(after)},
                'artifacts': {'patch': 'changes.patch', 'report': 'report.json'},
                'sandbox': copy.deepcopy(self._sandbox_info),
                'limitations': list(self.limitations) + integrity,
            }
            if self.source_review:
                report["clause_coverage"] = clause_coverage(report)
            if self.standard.get('legal_context'):
                report['legal_assessment'] = {
                    'status': 'context_required',
                    'conclusion': '已验证状态仅描述所选技术检查，实际法律适用与整体义务仍需结合部署确认。',
                    'context': copy.deepcopy(self.standard['legal_context'])}
            return report

    def save_report(self, report: dict) -> None:
        with self._lock:
            self._write_artifact('changes.patch', ''.join(c['patch'] for c in report['changes']))
            self._write_artifact('report.json', json.dumps(report, ensure_ascii=False, indent=2) + '\n')
