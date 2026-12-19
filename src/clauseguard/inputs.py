"""Bounded local repository/requirement bundles and static form acceptance."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from .sandbox import _safe_directory

# Static text snapshots never cross the project execution boundary.
SOURCE_FILES = 12000
SOURCE_BYTES = 64 * 1024 * 1024
SOURCE_FILE_BYTES = 2 * 1024 * 1024
SOURCE_DEPTH = 32

DEFAULT_BUNDLE = Path(__file__).resolve().parent / 'fixtures' / 'mdn-form' / 'bundle.json'
HTML_BOUNDARY = ('仅验证所选静态 HTML 的表单文字关联及原有控件行为；'
                 '法规适用性、浏览器渲染和其他无障碍要求需另行确认。')


def _relative(root: Path, value: str) -> Path:
    if not isinstance(value, str) or not value or any(ord(c) < 32 or ord(c) == 127 for c in value) or '\\' in value:
        raise ValueError('Expected a relative bundle path')
    p = Path(value)
    if p.is_absolute() or '..' in p.parts or any(x.startswith('.') for x in p.parts) or len(p.parts) > SOURCE_DEPTH:
        raise ValueError('Bundle path traversal and hidden paths are forbidden')
    result = root / p
    if any(x.is_symlink() for x in [result, *result.parents]):
        raise ValueError('Bundle symlinks are forbidden')
    return result


def _read(path: Path, limit: int = 512 * 1024) -> bytes:
    info = path.stat()
    if not path.is_file() or info.st_nlink != 1 or info.st_size > limit:
        raise ValueError('Bundle inputs must be bounded ordinary files')
    return path.read_bytes()


def _text(value, name: str, maximum: int = 8000) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.encode()) > maximum:
        raise ValueError('Invalid bundle text: ' + name)
    return value


def _web(value):
    _text(value, 'source URL', 2000)
    parsed = urlsplit(value)
    if parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('Evidence source must be an HTTP(S) URL')
    return value


def load_bundle(path: Path) -> dict:
    path = Path(path).absolute()
    _safe_directory(path.parent)
    if path.is_symlink():
        raise ValueError('Bundle symlinks are forbidden')
    data = json.loads(_read(path, 16 * 1024 * 1024))
    if not isinstance(data, dict) or not isinstance(data.get('id'), str):
        raise ValueError('Input manifest must be an object with a text id')
    if data.get('version') != 1 or not re.fullmatch(r'[a-z][a-z0-9-]{0,63}', data.get('id', '')):
        raise ValueError('Unknown bundle version or invalid id')
    case = {k: _text(data.get(k), k) for k in ('id', 'name', 'description', 'task')}
    repo = data.get('repository', {})
    if not isinstance(repo, dict):
        raise ValueError('Repository metadata must be an object')
    for k in ('name', 'license'):
        _text(repo.get(k), 'repository.' + k)
    if repo.get('kind') == 'local_snapshot':
        if repo.get('url'):
            _web(repo['url'])
        if repo.get('commit') is not None:
            raise ValueError('Local snapshots cannot claim an unverified commit')
    else:
        _web(repo.get('url'))
        if not isinstance(repo.get('commit'), str) or not re.fullmatch(r'[0-9a-f]{40}', repo['commit']):
            raise ValueError('Repository provenance requires an exact commit')
    root = _relative(path.parent, data.get('source_root'))
    _safe_directory(root)
    verification = data.get('verification', {})
    if not isinstance(verification, dict):
        raise ValueError('Verification metadata must be an object')
    static = verification.get('profile') == 'source-review' and not verification.get('project_test')
    files = data.get('files')
    if not isinstance(files, dict) or not 1 <= len(files) <= (SOURCE_FILES if static else 512):
        raise ValueError('Invalid number of source files')
    size = 0
    for name, digest in files.items():
        if not re.fullmatch(r'[0-9a-f]{64}', str(digest)):
            raise ValueError('Each source file requires a SHA-256 digest')
        content = _read(_relative(root, name), SOURCE_FILE_BYTES if static else 512 * 1024)
        if hashlib.sha256(content).hexdigest() != digest:
            raise ValueError('Reviewed source hash mismatch: ' + name)
        if Path(name).suffix.lower() not in {'.png','.jpg','.jpeg','.gif','.webp','.ico','.woff','.woff2'}:
            content.decode('utf-8')
        size += len(content)
    if size > (SOURCE_BYTES if static else 8 * 1024 * 1024) or 'standard.json' in files:
        raise ValueError('Oversized bundle or reserved standard.json')
    if repo.get('kind') == 'local_snapshot':
        version = 'sha256:' + hashlib.sha256(json.dumps(files, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        if repo.get('version') != version:
            raise ValueError('Local snapshot version does not match its file manifest')
    protected = data.get('protected_tests', [])
    if not isinstance(protected, list) or any(not isinstance(p, str) or p not in files for p in protected):
        raise ValueError('Protected tests must reference original files')
    profile = verification.get('profile')
    standard = json.loads(_read(_relative(path.parent, data.get('standard')), 8 * 1024 * 1024))
    if not isinstance(standard, dict):
        raise ValueError('Standard document must be an object')
    for k in ('name', 'version', 'license'):
        _text(standard.get(k), 'standard.' + k)
    if profile != 'source-review' or standard.get('source_url'):
        _web(standard.get('source_url'))
    requirements = standard.get('requirements')
    if not isinstance(requirements, list) or not (0 if profile == 'source-review' else 1) <= len(requirements) <= (68 if profile == 'web-accessibility' else 16):
        raise ValueError('One to sixteen versioned requirements required')
    ids = []
    for req in requirements:
        if not isinstance(req, dict):
            raise ValueError('Requirements must be objects')
        for k in ('id', 'title', 'text'):
            _text(req.get(k), 'requirement.' + k)
        _web(req.get('source_url'))
        ids.append(req['id'])
    if len(ids) != len(set(ids)):
        raise ValueError('Requirement IDs must be unique')
    if profile == 'source-review':
        from .standards import import_document, source_standard
        supported = source_standard(import_document(standard.get('document')))
    elif profile == 'web-accessibility':
        from .browser import standard_for
        supported = standard_for(ids)
    else:
        supported = json.loads(_read(DEFAULT_BUNDLE.parent / 'requirements.json'))
    if any(standard[k] != supported[k] for k in ('name', 'version', 'source_url')) or requirements != supported['requirements']:
        raise ValueError('html-form-labels 只支持已登记的 WCAG 2.1 / 1.3.1 原文与版本；其他条款须列为待补证')
    pending = standard.get('evidence_needed', [])
    if not isinstance(pending, list) or len(pending) > 32:
        raise ValueError('Pending evidence must be a bounded list')
    for entry in pending:
        if not isinstance(entry, dict) or entry.get('classification') not in {'evidence_required', 'context_required'}:
            raise ValueError('Unsupported evidence classification')
        _text(entry.get('title'), 'evidence title')
        if entry.get('source_url'):
            _web(entry['source_url'])
        if entry.get('text'):
            _text(entry['text'], 'evidence excerpt')
    plan = standard.get('assessment_plan')
    if plan is not None:
        if not isinstance(plan, dict):
            raise ValueError('Assessment plan must be an object')
        automatic = plan.get('automatic')
        if not isinstance(automatic, list) or any(not isinstance(entry, dict) for entry in automatic):
            raise ValueError('Automatic assessment must list supported requirements')
        if [entry.get('id') for entry in automatic] != ids or plan.get('needs_evidence') != pending:
            raise ValueError('Assessment plan must match supported requirements and pending evidence')
    if standard.get('document') is not None:
        from .standards import import_document
        document = import_document(standard['document'])
        if document != standard['document'] or standard.get('review_requirements') != document['requirements']:
            raise ValueError('Imported document and review obligations do not match their exact source')
    elif standard.get('review_requirements'):
        raise ValueError('Review requirements must reference an immutable imported document')
    legal = standard.get('legal_context')
    if legal is not None:
        if not isinstance(legal, dict):
            raise ValueError('Legal context must be an object')
        for k in ('name', 'version', 'article_id', 'text', 'scenario'):
            _text(legal.get(k), 'legal_context.' + k)
        _web(legal.get('source_url'))
    verification = data.get('verification', {})
    if not isinstance(verification, dict):
        raise ValueError('Verification must be an object')
    targets = verification.get('targets')
    if profile not in {'html-form-labels','web-accessibility','source-review'} or not isinstance(targets, dict):
        raise ValueError('Unknown review profile or invalid targets')
    if (profile == 'source-review' and targets) or (profile != 'source-review' and not 1 <= len(targets) <= 16):
        raise ValueError('Source review has no browser targets; web review requires 1–16 pages')
    if verification.get('project_test'):
        from .projects import validate_test_command
        validate_test_command(verification['project_test'])
    for name, controls in targets.items():
        if name not in files or Path(name).suffix.lower() not in {'.html', '.htm'} or not isinstance(controls, dict) or not (0 if profile == 'web-accessibility' else 1) <= len(controls) <= 32:
            raise ValueError('Form targets require listed HTML and named controls')
        for control, caption in controls.items():
            _text(control, 'control name', 200)
            _text(caption, 'control caption', 1000)
    return {'case': case, 'repository': repo, 'root': root, 'files': files,
            'protected_tests': protected, 'standard': standard, 'verification': verification}


def html_form_checks(before: dict, after: dict, targets: dict) -> list[dict]:
    """Check static associations and preserve the selected form's original inputs."""
    from html.parser import HTMLParser

    def norm(value):
        return ' '.join(value.split()).casefold()

    class Page(HTMLParser):
        def __init__(self, source):
            super().__init__(convert_charrefs=True)
            self.nodes, self.stack, self.visible_text = [], [], []
            self.feed(source)

        def handle_starttag(self, tag, attrs):
            duplicate_attrs = len(attrs) != len(dict(attrs))
            attrs = dict(attrs)
            parent = self.nodes[self.stack[-1]] if self.stack else None
            style = ''.join(attrs.get('style', '').lower().split())
            hidden = bool(parent and parent['hidden']) or 'hidden' in attrs or attrs.get('aria-hidden') == 'true' or 'display:none' in style or 'visibility:hidden' in style
            self.nodes.append({'tag': tag, 'attrs': attrs, 'parents': list(self.stack), 'text': '', 'data': '', 'hidden': hidden,
                               'disabled': 'disabled' in attrs or bool(parent and parent['disabled']),
                               'duplicate_attrs': duplicate_attrs})
            if tag not in {'input', 'img', 'meta', 'link', 'br', 'hr', 'area', 'base', 'embed', 'source', 'wbr'}:
                self.stack.append(len(self.nodes) - 1)

        def handle_startendtag(self, tag, attrs):
            self.handle_starttag(tag, attrs)
            self.handle_endtag(tag)

        def handle_endtag(self, tag):
            for pos in range(len(self.stack) - 1, -1, -1):
                if self.nodes[self.stack[pos]]['tag'] == tag:
                    del self.stack[pos:]
                    break

        def handle_data(self, text):
            if self.stack:
                self.nodes[self.stack[-1]]['data'] += text
            if any(self.nodes[i]['hidden'] or self.nodes[i]['tag'] in {'script', 'style'} for i in self.stack):
                return
            self.visible_text.append(text)
            for i in self.stack:
                self.nodes[i]['text'] += text

        def signature(self):
            form_positions = {index: number for number, index in enumerate(
                i for i, node in enumerate(self.nodes) if node['tag'] == 'form')}
            controls = []
            for n in self.nodes:
                if n['tag'] in {'input', 'select', 'textarea', 'button'}:
                    a = n['attrs']
                    owner = next((form_positions[i] for i in reversed(n['parents']) if i in form_positions), None)
                    if 'form' in a:
                        owners = [number for index, number in form_positions.items() if self.nodes[index]['attrs'].get('id') == a['form']]
                        owner = owners[0] if len(owners) == 1 else None
                    controls.append((n['tag'], tuple(sorted((k, v) for k, v in a.items()
                        if k not in {'id', 'aria-labelledby', 'aria-label'})), n['hidden'], n['disabled'], owner))
            forms = [tuple(sorted(n['attrs'].items())) for n in self.nodes if n['tag'] == 'form']
            return controls, forms

        def static_signature(self):
            assets = [(n['tag'], tuple(sorted(n['attrs'].items())), n['data'])
                      for n in self.nodes if n['tag'] in {'script', 'style', 'link'}]
            handlers = [tuple(sorted((k, v) for k, v in n['attrs'].items() if k.startswith('on'))) for n in self.nodes]
            handlers = [values for values in handlers if values]
            return ' '.join(' '.join(self.visible_text).split()), assets, handlers

    checks = []
    def add(name, passed, kind='regression'):
        checks.append({'name': name, 'kind': kind, 'status': 'pass' if passed else 'fail', 'details': 'static HTML observation'})

    for path, expected in targets.items():
        add(path + ':file_present', path in after)
        if path not in after:
            continue
        old, page = Page(before[path]), Page(after[path])
        add(path + ':original_form_behavior', old.signature() == page.signature())
        texts = ' '.join(n['text'] for n in page.nodes if not n['hidden'])
        add(path + ':visible_instructions', all(norm(c) in norm(texts) for c in expected.values()))
        add(path + ':static_page_preserved', not any(n['duplicate_attrs'] for n in page.nodes)
            and old.static_signature() == page.static_signature())
        by_id = {}
        for n in page.nodes:
            if n['attrs'].get('id'):
                by_id.setdefault(n['attrs']['id'], []).append(n)
        for name, caption in expected.items():
            controls = [n for n in page.nodes if n['tag'] in {'input', 'select', 'textarea'} and n['attrs'].get('name') == name]
            names = []
            if len(controls) == 1 and not controls[0]['hidden']:
                control = controls[0]; attrs = control['attrs']; identity = attrs.get('id')
                if identity and len(by_id.get(identity, [])) == 1:
                    names += [n['text'] for n in page.nodes if n['tag'] == 'label' and n['attrs'].get('for') == identity and not n['hidden']]
                names += [page.nodes[i]['text'] for i in control['parents'] if page.nodes[i]['tag'] == 'label' and not page.nodes[i]['hidden']]
                refs = attrs.get('aria-labelledby', '').split()
                if refs and all(len(by_id.get(ref, [])) == 1 and not by_id[ref][0]['hidden'] for ref in refs):
                    names.append(' '.join(by_id[ref][0]['text'] for ref in refs))
            add(path + ':label:' + name, any(norm(caption) == norm(label) for label in names), 'accessibility')
    return checks
