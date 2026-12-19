"""Prepare bounded static form snapshots without executing imported code."""
from __future__ import annotations
import copy
import base64
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import unicodedata
from urllib.parse import urlsplit
from uuid import uuid4
from tempfile import TemporaryDirectory
from .inputs import DEFAULT_BUNDLE, _read, _relative, _text, _web, load_bundle
from .sandbox import _safe_directory
from .inputs import SOURCE_FILES, SOURCE_BYTES, SOURCE_FILE_BYTES

class _FormSource(HTMLParser):
    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.nodes, self.stack = [], []
        self.feed(text)
    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if len(values) != len(attrs):
            raise ValueError('页面存在重复属性，请核对原始文件')
        parent = self.stack[-1] if self.stack else None
        style = ''.join((values.get('style') or '').lower().split())
        hidden = ('hidden' in values or values.get('aria-hidden') == 'true' or 'display:none' in style or 'visibility:hidden' in style
                  or (parent is not None and self.nodes[parent]['hidden']))
        self.nodes.append({'tag': tag, 'attrs': values, 'parents': self.stack[:], 'parent': parent, 'hidden': hidden, 'text': ''})
        if tag not in {'input', 'meta', 'link', 'img', 'br', 'hr', 'area', 'base', 'embed', 'source', 'wbr'}:
            self.stack.append(len(self.nodes) - 1)
    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)
    def handle_endtag(self, tag):
        for pos in range(len(self.stack) - 1, -1, -1):
            if self.nodes[self.stack[pos]]['tag'] == tag:
                del self.stack[pos:]
                break
    def handle_data(self, data):
        if any(self.nodes[i]['hidden'] or self.nodes[i]['tag'] in {'script', 'style'} for i in self.stack):
            return
        for i in self.stack:
            self.nodes[i]['text'] += data
    def controls(self):
        result, by_id = {}, {}
        for node in self.nodes:
            if node['attrs'].get('id'):
                by_id.setdefault(node['attrs']['id'], []).append(node)
        for index, node in enumerate(self.nodes):
            a = node['attrs']
            if node['hidden'] or node['tag'] not in {'input', 'select', 'textarea'} or (a.get('type') or '').lower() in {'hidden', 'submit', 'button', 'reset'}:
                continue
            if len(result) >= 32:
                raise ValueError('每页最多准备 32 个命名控件')
            name = a.get('name', '')
            if not name or name in result:
                raise ValueError('自动准备需要每个待检查控件有唯一的 name')
            captions = [n['text'].strip() for n in self.nodes if n['tag'] == 'label' and a.get('id') and n['attrs'].get('for') == a['id'] and n['text'].strip()]
            captions += [self.nodes[i]['text'].strip() for i in node['parents'] if self.nodes[i]['tag'] == 'label' and self.nodes[i]['text'].strip()]
            refs = (a.get('aria-labelledby') or '').split()
            if refs and all(len(by_id.get(ref, [])) == 1 for ref in refs):
                captions.append(' '.join(by_id[ref][0]['text'].strip() for ref in refs))
            if not captions:
                prior = [n for n in self.nodes[:index] if n['parent'] == node['parent'] and n['tag'] not in {'input', 'select', 'textarea', 'button', 'script', 'style'} and n['text'].strip()]
                if prior:
                    captions.append(prior[-1]['text'].strip())
            if not captions or not captions[0]:
                raise ValueError('无法确定控件 ' + name + ' 的原有可见提示，请补充明确的表单输入')
            result[_text(name, 'control name', 200)] = _text(captions[0], 'visible caption', 1000)
        return result

def bundle_digest(bundle: dict) -> str:
    facts = {k: bundle[k] for k in ('case', 'repository', 'files', 'standard', 'verification')}
    return hashlib.sha256(json.dumps(facts, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

def input_preview(bundle: dict, review: dict) -> dict:
    return {'id': bundle['case']['id'], 'name': bundle['case']['name'],
            'repository': bundle['repository'], 'standard': bundle['standard'],
            'version': bundle['repository'].get('version', bundle['repository'].get('commit')),
            'files': [{'path': p, 'sha256': h} for p, h in bundle['files'].items()],
            'targets': bundle['verification']['targets'],
            'profile': bundle['verification']['profile'], 'project_test': bundle['verification'].get('project_test'),
            'protected_tests': bundle['protected_tests'],
            'assessment_plan': bundle['standard'].get('assessment_plan', {}),
            'digest': review['digest'], 'confirmed': review['confirmed']}

def prepare_input(payload: dict, store: Path, *, provenance: dict | None = None, protected_tests: list[str] | None = None) -> tuple[dict, dict]:
    if not isinstance(payload, dict):
        raise ValueError('输入准备请求须为对象')
    profile = payload.get('profile', 'html-form-labels')
    if profile not in {'html-form-labels','web-accessibility','source-review'}:raise ValueError('未知检查类型')
    source_review = profile == 'source-review'
    static = source_review and not payload.get('project_test')
    snapshot_limit = SOURCE_FILES if static else (512 if profile in {'web-accessibility', 'source-review'} else 128)
    incoming = payload.get('files')
    if not isinstance(incoming, list) or not 1 <= len(incoming) <= (snapshot_limit if source_review else 16):
        raise ValueError('请选择有界源码文件；网页检查最多 16 个 HTML 入口')
    content, hashes, targets, seen = {}, {}, {}, set()
    for item in incoming:
        if not isinstance(item, dict):
            raise ValueError('文件数据格式不正确')
        name = unicodedata.normalize('NFC', _text(item.get('path'), 'file path', 1000))
        relative = _relative(Path('/input'), name).relative_to('/input').as_posix()
        if relative.casefold() in seen or (not source_review and Path(relative).suffix.lower() not in {'.html', '.htm'}):
            raise ValueError('快照路径不能重复，网页入口须为 HTML')
        seen.add(relative.casefold())
        text = item.get('content')
        if not isinstance(text, str):
            raise ValueError('文件须为 UTF-8 文本')
        data = text.encode('utf-8')
        if (not data and not source_review) or b'\x00' in data or len(data) > (SOURCE_FILE_BYTES if static else (512 if source_review else 128) * 1024):
            raise ValueError('请检查 UTF-8 编码和文件大小（纯静态源码 2 MiB，执行模式 512 KiB，HTML 入口 128 KiB）')
        content[relative], hashes[relative] = data, hashlib.sha256(data).hexdigest()
        if profile == 'web-accessibility':
            targets[relative] = {}
        elif not source_review:
            controls = _FormSource(text).controls()
            if controls:targets[relative] = controls
    context = payload.get('context_files', [])
    if not isinstance(context, list) or len(context) + len(content) > snapshot_limit:
        raise ValueError('项目快照超过本轮源码文件上限')
    for item in context:
        if not isinstance(item, dict):
            raise ValueError('上下文文件格式不正确')
        relative = _relative(Path('/input'), item.get('path')).relative_to('/input').as_posix()
        if relative.casefold() in seen or Path(relative).suffix.lower() not in {'.html', '.htm', '.svg', '.css', '.js', '.mjs', '.cjs', '.jsx', '.ts', '.tsx', '.vue', '.svelte', '.py', '.json', '.md', '.txt'}:
            raise ValueError('不支持的项目上下文文件或重复路径')
        text = item.get('content')
        if not isinstance(text, str) or len(text.encode()) > (512 if profile in {'web-accessibility','source-review'} else 128) * 1024:
            raise ValueError('项目上下文文件须为有界 UTF-8 文本，浏览器项目单文件最多 512 KiB')
        if Path(relative).name.endswith('.json') and Path(relative).name not in {'package.json', 'tsconfig.json', 'jsconfig.json'}:
            raise ValueError('JSON 上下文仅接收项目声明，不接收凭据和数据文件')
        data = text.encode(); seen.add(relative.casefold())
        content[relative], hashes[relative] = data, hashlib.sha256(data).hexdigest()
    assets = payload.get('asset_files', [])
    if not isinstance(assets,list) or len(assets)+len(content)>snapshot_limit:raise ValueError('源码与资源文件超过本轮数量上限')
    for asset in assets:
        if not isinstance(asset,dict):raise ValueError('资源文件须为对象')
        name=_relative(Path('/input'),asset.get('path')).relative_to('/input').as_posix()
        if Path(name).suffix.lower() not in {'.png','.jpg','.jpeg','.gif','.webp','.ico','.woff','.woff2'} or name.casefold() in seen:
            raise ValueError('不支持的资源类型或重复路径')
        encoded=asset.get('base64')
        if not isinstance(encoded,str) or len(encoded)>710000:raise ValueError('资源文件过大')
        try:data=base64.b64decode(encoded,validate=True)
        except ValueError as exc:raise ValueError('资源文件编码无效') from exc
        if not data or len(data)>(512 if profile in {'web-accessibility','source-review'} else 128)*1024:raise ValueError('资源文件超过单文件上限')
        content[name]=data;hashes[name]=hashlib.sha256(data).hexdigest();seen.add(name.casefold())
    if sum(map(len, content.values())) > (SOURCE_BYTES if static else (8 if profile in {'web-accessibility','source-review'} else 2) * 1024 * 1024) or (not targets and not source_review):
        raise ValueError('源码量超过本轮上限，或没有可检查的 HTML 入口／表单控件')
    base = load_bundle(DEFAULT_BUNDLE)
    standard = copy.deepcopy(base['standard'])
    legal = standard.pop('legal_context', None)
    if profile == 'web-accessibility':
        from .browser import standard_for
        standard = standard_for(payload.get('rule_ids'))
    if payload.get('requirements_document'):
        from .standards import import_document
        document = import_document(payload['requirements_document'])
        standard['document'] = document
        standard['review_requirements'] = document['requirements']
    if source_review:
        from .standards import source_standard
        if 'document' not in standard:raise ValueError('源码审查需要提供有名称、版本和原文的条款文档')
        standard = source_standard(standard['document'])
    pending = []
    preset = payload.get('legal_preset', 'none')
    if preset not in {'none', 'eu-public-web'}:
        raise ValueError('未知法规场景')
    scenario = payload.get('scenario', '')
    if scenario:
        scenario = _text(scenario, 'scenario')
    if preset == 'eu-public-web':
        if scenario:
            legal['scenario'] = scenario
        standard['legal_context'] = legal
        pending.append({'title': legal['name'] + ' ' + legal['article_id'], 'source_url': legal['source_url'],
                        'classification': 'context_required', 'reason': '义务主体、部署场景及适用例外需补充资料确认。'})
    extra = payload.get('source_url') or ''
    excerpt = payload.get('clause_text', '')
    if not isinstance(excerpt, str) or len(excerpt.encode()) > 8000:
        raise ValueError('条款摘录最多 8000 字节')
    if extra:
        _web(extra)
    known = next((r for r in standard['requirements'] if extra == r['source_url']), None)
    same_quote = known and ' '.join(excerpt.split()) == ' '.join(known['text'].split())
    if (extra or excerpt) and not (known and (not excerpt or same_quote)):
        title = '用户提供来源 · ' + urlsplit(extra).hostname if extra else '原文摘录（来源待补充）'
        pending.append({'title': title, 'source_url': extra, 'text': excerpt, 'version': '待核对',
                        'classification': 'evidence_required',
                        'reason': '原文版本、适用性及对应规则需补充核对，本次不自动判定此来源通过。'})
    standard['evidence_needed'] = pending
    standard['assessment_plan'] = {
        'automatic': [{'id': r['id'], 'title': r['title'], 'source_url': r['source_url'],
                       'classification': 'technical_check', 'scope': ('真实浏览器中执行所选 axe-core 规则' if profile in {'web-accessibility','source-review'} else '静态页面中的可见提示与命名控件关联')} for r in standard['requirements']],
        'needs_evidence': pending, 'scenario': scenario,
        'boundary': ('浏览器按已确认的页面入口和视口执行所选规则；用户文档由 Agent 逐条收集源码证据，人工确认最终适用与充分性。' if profile in {'web-accessibility','source-review'} else '仅检查确认的静态表单关联，动态状态及其他条款需另行验证。')}
    identity = 'input-' + uuid4().hex[:16]
    name = _text(payload.get('name') or Path(next(iter(content))).stem, 'input name', 200)
    url = payload.get('repository_url', '')
    if url:
        _web(url)
    version = 'sha256:' + hashlib.sha256(json.dumps(hashes, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    manifest = {'version': 1, 'id': identity, 'name': name,
                'description': '用户选定 HTML 的内容快照，仅审查已确认范围。',
                'task': base['case']['task'] + ' 仅 requirements 属于本次自动检查，evidence_needed 保持待补证，不得写成自动通过。',
                'repository': {'name': name, 'kind': 'local_snapshot', 'url': url, 'commit': None,
                               'version': version, 'license': '用户提供，许可与处理权限由输入确认'},
                'source_root': 'source', 'files': hashes, 'protected_tests': list(dict.fromkeys((protected_tests or []) + [a['path'] for a in assets])), 'standard': 'requirements.json',
                'verification': {'profile': profile, 'targets': targets}}
    if profile == 'web-accessibility':
        manifest['description'] = '用户确认的 Web 项目内容快照，包含源码上下文、规则与版本化条款。'
        manifest['task'] = ('审查所选 Web 仓库快照。先读取 standard.json 与项目源码、原有测试及宿主浏览器基线；依据 requirements 中的规则修复实际问题，'
            '通过 read_evidence(section=verification) 查看宿主汇总，并以 read_evidence(section=browser,offset=0,limit=4) 分页读完实际 DOM 失败与待复核证据。运行配置的 project_test 原有项目测试；有 Python 测试时也执行快照内回归，原有测试与标准只读。'
            '对于 review_requirements 中的每个用户条款，必须用 record_clause_assessment 记录适用性、实际源码证据与欠缺资料；不得将这些意见写成自动合规通过。')
    if source_review:
        standard['assessment_plan']['boundary'] = '依据原始条款静态追踪源码、接口、构建与配置。独立 Agent 复核源码与补丁；仅在明确配置项目测试时执行代码。运行状态、部署事实及法律适用性保留人工复核。'
        manifest['description'] = '用户确认的仓库源码与版本化条款快照；无需 HTML、浏览器或构建服务。'
        manifest['task'] = ('读取 standard.json，按条款追踪仓库中的实现、调用者、接口、构建配置与原有测试。'
            '对每个 review_requirements 记录适用性、原始源码引用及具体缺失证据。'
            '只有能以源码证实的违反才用 record_finding 引用该条款 ID；零发现合法，不把部署未知当成缺陷。'
            '修复可证实的问题，保留原有功能。静态模式未配置 project_test 时禁止执行，不新建伪测试证明合规；'
            '若明确配置 project_test，则在沙箱执行，并记录真实失败。独立审查必须核对原文、原始与修改后源码及完整补丁。'
            '最终区分源码复核、运行测试与人工待办，绝不宣称法规自动通过。')
    if provenance:
        manifest['repository'].update(provenance)
    if payload.get('project_test'):
        from .projects import validate_test_command
        manifest['verification']['project_test'] = validate_test_command(payload['project_test'])
    store.mkdir(parents=True, exist_ok=True, mode=0o700)
    _safe_directory(store)
    destination = store / identity
    with TemporaryDirectory(dir=store, prefix='_pending-') as temporary:
        root = Path(temporary)
        for path, data in content.items():
            dest = root / 'source' / path
            dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with dest.open('xb') as stream:
                stream.write(data)
            dest.chmod(0o600)
        for filename, value in [('requirements.json', standard), ('bundle.json', manifest)]:
            target = root / filename
            target.write_text(json.dumps(value, ensure_ascii=False, indent=2))
            target.chmod(0o600)
        bundle = load_bundle(root / 'bundle.json')
        review = {'digest': bundle_digest(bundle), 'confirmed': False}
        save_review(root, review)
        root.rename(destination)
    return load_bundle(destination / 'bundle.json'), review

def save_review(root: Path, review: dict):
    path, temporary = root / 'review.json', root / 'review.tmp'
    if path.is_symlink() or temporary.is_symlink():
        raise ValueError('确认记录不能是符号链接')
    temporary.write_text(json.dumps(review))
    temporary.chmod(0o600)
    temporary.replace(path)

def restore_inputs(store: Path):
    if not store.exists():
        return
    _safe_directory(store)
    for root in sorted(store.iterdir()):
        if not (root.name.startswith('input-') or root.name.startswith('_pending-') or (root / 'bundle.json').exists()):
            continue
        notice = {'id': root.name, 'name': root.name, 'can_confirm': False}
        if root.name.startswith('_pending-'):
            notice['message'] = '上次输入准备未完成，已有文件已保留，请重新选择原文件准备输入。'
            yield None, notice
            continue
        try:
            _safe_directory(root)
            manifest = root / 'bundle.json'
            if manifest.is_symlink():
                raise ValueError('输入清单不能是符号链接')
            data = json.loads(_read(manifest))
            if isinstance(data, dict) and isinstance(data.get('name'), str):
                notice['name'] = data['name'][:200]
            bundle = load_bundle(manifest)
            if bundle['case']['id'] != root.name:
                raise ValueError('输入目录与 ID 不一致')
        except (OSError, ValueError, TypeError):
            notice['message'] = '保存的输入快照缺失、损坏或摘要不一致，已隔离保留，请重新准备输入。'
            yield None, notice
            continue
        digest = bundle_digest(bundle)
        try:
            path = root / 'review.json'
            if path.is_symlink():
                raise ValueError('确认记录不能是符号链接')
            review = json.loads(_read(path))
            if not isinstance(review, dict) or type(review.get('confirmed')) is not bool or review.get('digest') != digest:
                raise ValueError('确认记录与输入不一致')
        except (OSError, ValueError, TypeError):
            review = {'digest': digest, 'confirmed': False, 'recovery_notice': {
                'id': root.name, 'name': bundle['case']['name'], 'can_confirm': True,
                'message': '源码快照有效，确认记录需要重新核对；请重新确认当前检查范围。'}}
        yield bundle, review
