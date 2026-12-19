"""Local project snapshots, safe adoption and longitudinal findings."""
from __future__ import annotations
import copy
from difflib import SequenceMatcher
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import shlex
import stat
import subprocess
import threading
from uuid import uuid4

from .inputs import _read, _relative, _text, load_bundle
from .preparation import prepare_input, bundle_digest
from .sandbox import _safe_directory

BINARY_EXTENSIONS = {'.png','.jpg','.jpeg','.gif','.webp','.ico','.woff','.woff2'}
SOURCE_EXTENSIONS = {'.svg','.html','.htm','.css','.js','.mjs','.cjs','.jsx','.ts','.tsx','.vue','.svelte','.py'}
IGNORED = {'node_modules','vendor','dist','build','coverage','__pycache__','venv','env'}
DENIED_NAMES = {'credentials','secrets','secret','id_rsa','id_ed25519','service-account.json'}
_locks: dict[str, threading.RLock] = {}

def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

def write_private(path: Path, value: dict):
    _safe_directory(path.parent)
    if path.is_symlink(): raise ValueError('记录路径不能是符号链接')
    temporary = path.with_name(path.name + '.' + uuid4().hex + '.tmp')
    with temporary.open('x', encoding='utf-8') as stream:
        json.dump(value,stream,ensure_ascii=False,indent=2)
    temporary.chmod(0o600); temporary.replace(path)

def git(root: Path, *arguments: str, optional=False) -> str:
    command=['/usr/bin/git','-c','core.fsmonitor=false','-c','core.hooksPath=/dev/null','-C',str(root),*arguments]
    result=subprocess.run(command,capture_output=True,timeout=10,env={'PATH':'/usr/bin:/bin','HOME':str(root),'GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_TERMINAL_PROMPT':'0'})
    if result.returncode:
        if optional:return ''
        raise ValueError('无法读取本地 Git 仓库，请确认路径与权限')
    return result.stdout.decode('utf-8')

def validate_test_command(value) -> dict:
    if not isinstance(value, dict) or set(value)-{'runtime','arguments'}:
        raise ValueError('项目测试须包含 runtime 与 arguments')
    runtime,args=value.get('runtime'),value.get('arguments')
    if runtime not in {'python','node'} or not isinstance(args,list) or not args or len(args)>32 or any(not isinstance(a,str) or not a or '\x00' in a or len(a)>1000 for a in args):
        raise ValueError('项目测试只支持已安装的 Python 或 Node，参数为非空数组')
    if runtime=='python' and not (args[:2]==['-m','unittest'] or (args[0].endswith('.py') and Path(args[0]).name.startswith('test'))):
        raise ValueError('Python 项目回归使用 unittest 或已有 test*.py，不把任意成功命令当作测试')
    if runtime=='node' and (args[0]!='--test' or any(a.startswith('-') for a in args[1:])):
        raise ValueError('Node 项目测试使用 --test 和相对测试文件路径，不执行安装器或任意运行参数')
    if any(Path(a).is_absolute() or '..' in Path(a).parts for a in args):
        raise ValueError('项目测试参数须留在快照内')
    return {'runtime':runtime,'arguments':args}

def scan_repository(path: str, *, source_paths: str = '', profile: str = 'web-accessibility') -> dict:
    root=Path(_text(path,'repository path',2000)).expanduser().absolute()
    _safe_directory(root)
    if not root.is_dir() or root==Path(root.anchor) or root==Path.home():
        raise ValueError('请选择具体项目目录，不能扫描整个磁盘或用户主目录')
    if git(root,'rev-parse','--show-toplevel',optional=True).strip()!=str(root):
        raise ValueError('请选择本地 Git 仓库根目录；普通 HTML 目录仍可使用文件上传入口')
    head=git(root,'rev-parse','HEAD',optional=True).strip()
    branch=git(root,'symbolic-ref','--short','-q','HEAD',optional=True).strip()
    names=git(root,'ls-files','--cached','--others','--exclude-standard','-z').split('\0')
    if not isinstance(source_paths,str) or len(source_paths)>8000:raise ValueError('源码范围须为逐行的仓库内文件或目录')
    scopes=[str(_relative(root,p.strip()).relative_to(root)) for p in source_paths.splitlines() if p.strip()]
    if any(not (root/p).exists() for p in scopes):raise ValueError('源码范围包含不存在的路径')
    selected,assets,excluded,protected={},{},[],[]
    for name in sorted(set(n for n in names if n)):
        p=Path(name);parts=p.parts;reason=''
        if any(part.startswith('.') or part in IGNORED for part in parts) or p.name.lower() in DENIED_NAMES or any(token in p.name.lower() for token in ('secret','credential','private-key')):
            reason='私有配置、依赖或生成目录已排除'
        elif scopes and not any(name==s or name.startswith(s+'/') for s in scopes):
            reason='不在本次确认的源码范围'
        elif p.suffix.lower() in {'.pem','.key','.p12','.pfx','.keystore'} or p.name.endswith('.lock') or p.name in {'package-lock.json','yarn.lock','pnpm-lock.yaml'}:
            reason='凭据或生成的依赖锁文件已排除'
        elif profile != 'source-review' and p.suffix.lower() not in SOURCE_EXTENSIONS | BINARY_EXTENSIONS and p.name not in {'package.json','tsconfig.json','jsconfig.json'}:
            reason='不属于本次源码类型'
        if reason:
            excluded.append({'path':name,'reason':reason});continue
        try:
            file=_relative(root,name);data=_read(file)
            if p.suffix.lower() in BINARY_EXTENSIONS:
                assets[name]=data;protected.append(name);continue
            text=data.decode('utf-8')
            if '\x00' in text:raise ValueError('Binary source')
        except (OSError,ValueError,UnicodeError):
            excluded.append({'path':name,'reason':'文件过大、链接、缺失或非 UTF-8'});continue
        if name=='standard.json': raise ValueError('项目包含保留路径 standard.json，请调整输入范围')
        selected[name]=text
        if p.name.startswith('test') and p.suffix=='.py' or re.search(r'(^|[./_-])(test|spec)([./_-]|$)',name): protected.append(name)
    if not selected or len(selected)+len(assets)>512 or sum(len(t.encode()) for t in selected.values())+sum(map(len,assets.values()))>8*1024*1024:
        raise ValueError('本地项目快照需有源码，最多 512 个文件、8 MiB；请先通过 .gitignore 排除无关内容')
    files={**{name:sha(text.encode()) for name,text in selected.items()},**{name:sha(data) for name,data in assets.items()}}
    return {'root':root,'files':selected,'assets':assets,'hashes':files,'excluded':excluded[:500],
            'git_commit':head or None,'git_branch':branch or '(unborn/detached)',
            'git_dirty':bool(git(root,'status','--porcelain','--untracked-files=normal','--ignore-submodules=all')),
            'protected_tests':protected}

def load_projects(store: Path):
    if not store.exists(): return
    _safe_directory(store)
    for path in sorted(store.glob('project-*.json')):
        try:
            if path.is_symlink(): raise ValueError('项目记录不能是链接')
            value=json.loads(_read(path))
            if not isinstance(value,dict) or value.get('id')+'.json'!=path.name or not isinstance(value.get('root'),str) or not isinstance(value.get('options'),dict):raise ValueError('项目记录不完整')
            yield value
        except (OSError,ValueError,TypeError):continue

def public_project(project: dict) -> dict:
    return {k:copy.deepcopy(v) for k,v in project.items() if k!='options'}

def prepare_repository(payload: dict, input_store: Path, project_store: Path, previous: dict|None=None):
    if not isinstance(payload,dict):raise ValueError('项目输入须为对象')
    identity=previous['id'] if previous else 'project-'+uuid4().hex[:16]
    options=copy.deepcopy(previous['options'] if previous else {})
    allowed={'name','profile','rule_ids','repository_url','legal_preset','source_url','clause_text','scenario','requirements_document','project_test','project_test_command','page_paths','source_paths'}
    if set(payload)-allowed-{'path'}:raise ValueError('项目请求包含未知字段')
    options.update({k:copy.deepcopy(v) for k,v in payload.items() if k in allowed})
    options.setdefault('profile','web-accessibility')
    scan=scan_repository(payload.get('path',previous['root'] if previous else ''),source_paths=options.get('source_paths',''),profile=options['profile'])
    if previous and str(scan['root'])!=previous['root']:raise ValueError('已有项目不能更换仓库根目录，请另建项目')
    options['name']=_text(options.get('name') or scan['root'].name,'project name',200)
    if 'project_test_command' in payload and not payload['project_test_command']:options.pop('project_test',None)
    if options.get('project_test_command'):
        tokens=shlex.split(_text(options['project_test_command'],'project test command',4000))
        if not tokens or tokens[0] not in {'node','python','python3'}:raise ValueError('原有测试命令以 node、python 或 python3 开始，不执行 shell 或安装器')
        options['project_test']=validate_test_command({'runtime':'node' if tokens[0]=='node' else 'python','arguments':tokens[1:]})
    incoming={**options,'files':[],'context_files':[],'asset_files':[{'path':name,'base64':base64.b64encode(data).decode()} for name,data in scan['assets'].items()]}
    html={name for name in scan['files'] if Path(name).suffix.lower() in {'.html','.htm'}}
    page_paths=options.get('page_paths') or ''
    if not isinstance(page_paths,str):raise ValueError('页面入口每行填写一个仓库内相对路径')
    pages={p.strip() for p in page_paths.splitlines() if p.strip()} or html
    if options['profile']!='source-review' and (not pages<=html or not 1<=len(pages)<=16):raise ValueError(f'本次发现 {len(html)} 个 HTML 入口；每轮选择 1 至 16 个现有入口，请在页面入口字段逐行填写路径')
    for name,text in scan['files'].items():
        incoming['files' if options['profile']=='source-review' or name in pages else 'context_files'].append({'path':name,'content':text})
    if not incoming['files']:raise ValueError('当前 Web 验证需要仓库中存在 HTML 入口文件')
    provenance={k:scan[k] for k in ('git_commit','git_branch','git_dirty')};provenance.update(project_id=identity,source_paths=options.get('source_paths',''),scan_profile=options['profile'])
    bundle,review=prepare_input(incoming,input_store,provenance=provenance,protected_tests=scan['protected_tests'])
    project={'id':identity,'name':options['name'],'root':str(scan['root']),'case_id':bundle['case']['id'],
             'version':bundle['repository']['version'],'options':options,'excluded':scan['excluded'],**provenance}
    project_store.mkdir(parents=True,exist_ok=True,mode=0o700);write_private(project_store/(identity+'.json'),project)
    return project,bundle,review

def finding_key(finding: dict) -> str:
    snippet=' '.join(finding.get('evidence',{}).get('snippet','').split())
    fact=[finding.get('requirement_id'),finding.get('file'),finding.get('line_start'),finding.get('line_end'),snippet,finding.get('id')]
    return sha(json.dumps(fact,ensure_ascii=False).encode())[:24]

def compare_runs(report: dict, previous: dict|None, *, current_bundle=None, previous_bundle=None) -> dict:
    def basis(value):
        standard=value.get('standard',{}); document=standard.get('document',{})
        rules={r['id']: [standard.get('name'),standard.get('version'),r] for r in standard.get('requirements',[])}
        rules.update({r['id']:[document.get('title'),document.get('version'),document.get('sha256'),r] for r in standard.get('review_requirements',[])})
        return rules
    def coverage(value):
        if value.get('input_profile')=='source-review':
            return set(value.get('repository',{}).get('reviewed_paths',[]))
        return set(value.get('scope',{}).get('assessed_pages',[]))
    prior=previous or {}; current_basis,old_basis=basis(report),basis(prior)
    common={key for key in current_basis.keys() & old_basis.keys() if current_basis[key]==old_basis[key]}
    pages=coverage(report) & coverage(prior)
    same_profile=report.get('input_profile')==prior.get('input_profile')
    comparable=same_profile and all(v.get('outcome') in {'verified','no_findings','reviewed'} for v in (report,prior))
    def included(f):
        return comparable and f.get('requirement_id') in common and f.get('file') in pages
    current = [f for f in report.get('findings', []) if previous is None or included(f)]
    old = [f for f in prior.get('findings', []) if included(f)]
    matched, uncertain_current, uncertain_old = {}, set(), set()
    source_maps = {}
    def source_map(path):
        if path in source_maps: return source_maps[path]
        value = None
        if current_bundle is not None and previous_bundle is not None:
            try:
                texts = []
                for bundle, result in ((previous_bundle, prior), (current_bundle, report)):
                    data = _read(_relative(bundle['root'], path))
                    expected = result.get('repository', {}).get('baseline_sha256', {}).get(path, bundle['files'].get(path))
                    if sha(data) != expected: raise ValueError('Source version changed')
                    texts.append(data.decode('utf-8'))
                blocks = SequenceMatcher(None, texts[0].splitlines(), texts[1].splitlines()).get_opcodes()
                value = (texts, blocks)
            except (OSError, ValueError, UnicodeError): pass
        source_maps[path] = value
        return value
    def related(before, after, mapping):
        start, end = before.get('line_start'), before.get('line_end')
        target_start, target_end = after.get('line_start'), after.get('line_end')
        if mapping is not None and all(type(n) is int for n in (start, end, target_start, target_end)):
            texts, blocks = mapping
            quote = before.get('evidence', {}).get('snippet', '').strip()
            if quote and quote == after.get('evidence', {}).get('snippet', '').strip():
                counts = [text.count(quote) for text in texts]
                if min(counts) > 0 and max(counts) > 1 and counts[0] != counts[1]: return True
            for kind, a, b, c, d in blocks:
                if kind not in {'equal', 'replace'} or max(start-1, a) >= min(end, b): continue
                if kind == 'equal': c, d = c + max(start-1-a, 0), c + min(end-a, b-a)
                if max(target_start-1, c) < min(target_end, d): return True
            snippet = before.get('evidence', {}).get('snippet', '')
            if snippet and all(text.count(snippet) == 1 for text in texts):
                line = texts[1].count('\n', 0, texts[1].index(snippet)) + 1
                return max(line, target_start) <= min(line + len(snippet.splitlines()) - 1, target_end)
            return False
        return False
    groups = {(f.get('requirement_id'), f.get('file')) for f in current + old}
    for requirement, path in groups:
        left = [i for i, f in enumerate(old) if (f.get('requirement_id'), f.get('file')) == (requirement, path)]
        right = [j for j, f in enumerate(current) if (f.get('requirement_id'), f.get('file')) == (requirement, path)]
        if not left or not right: continue
        mapping = source_map(path)
        positioned = all(type(f.get('line_start')) is int and type(f.get('line_end')) is int for f in [old[i] for i in left] + [current[j] for j in right])
        if mapping is None or not positioned or not any(b[0] == 'equal' for b in mapping[1]):
            uncertain_old.update(left); uncertain_current.update(right); continue
        candidates = {j: [i for i in left if related(old[i], current[j], mapping)] for j in right}
        for j, choices in candidates.items():
            if len(choices) == 1 and sum(choices[0] in values for values in candidates.values()) == 1:
                matched[j] = choices[0]
            elif choices:
                uncertain_current.add(j); uncertain_old.update(choices)

    def entry(f, key=None): return {'key': key or finding_key(f), 'id':f['id'], 'title':f['title']}
    return {'previous_case_id':prior.get('case_id'),'first_review':previous is None,
        'scope_changed':bool(previous and (current_basis!=old_basis or coverage(report)!=coverage(prior) or not same_profile)),
        'uncompared_current':[f['id'] for f in report.get('findings',[]) if previous and not included(f)] + [current[j]['id'] for j in sorted(uncertain_current)],
        'uncompared_previous':[f['id'] for f in prior.get('findings',[]) if not included(f)] + [old[i]['id'] for i in sorted(uncertain_old)],
        'new':[entry(f) for j, f in enumerate(current) if j not in matched and j not in uncertain_current],
        'continuing':[entry(current[j], finding_key(old[i])) for j, i in matched.items()],
        'no_longer_observed':[entry(f) for i, f in enumerate(old) if i not in matched.values() and i not in uncertain_old]}

def adoption_preview(project: dict, report: dict, run_dir: Path) -> dict:
    if report.get('outcome') not in {'verified','no_findings','reviewed'} or not report.get('agent',{}).get('completed') or report.get('agent',{}).get('mode')!='live':
        raise ValueError('只有本项目已完成并通过审查的实时结果可采纳')
    if report.get('repository',{}).get('project_id')!=project['id']:raise ValueError('结果不属于该项目')
    if report.get('outcome')=='reviewed':
        from .collaboration import evidence_id
        reviews=report.get('collaboration',{}).get('reviews',[])
        if not reviews or reviews[-1].get('decision')!='approve' or reviews[-1].get('snapshot_id')!=evidence_id(report):
            raise ValueError('静态审查缺少当前源码与补丁的独立批准')
    scan=scan_repository(project['root'],source_paths=report['repository'].get('source_paths',''),profile=report['repository'].get('scan_profile','web-accessibility'))
    if scan['hashes']!=report['repository']['baseline_sha256'] or scan['git_commit']!=report['repository'].get('git_commit'):
        raise ValueError('原仓库已变化，请重新检查；不会覆盖已有改动')
    items=[]
    for change in report.get('changes',[]):
        name=change['file'];target=_relative(scan['root'],name);source=_relative(run_dir/'workspace',name)
        if change.get('before_sha256') is None and target.exists():raise ValueError('新增文件与原仓库冲突：'+name)
        data=_read(source) if change.get('after_sha256') is not None else None
        if data is not None and sha(data)!=change['after_sha256']:raise ValueError('交付工作区已变化')
        items.append({**change,'exists':target.exists()})
    facts={'project_id':project['id'],'case_id':report['case_id'],'changes':items,'git_commit':scan['git_commit']}
    return {**facts,'digest':sha(json.dumps(facts,sort_keys=True,ensure_ascii=False).encode())}

def _replace_bytes(target: Path, data: bytes, mode: int):
    temporary=target.with_name(target.name+".clauseguard-"+uuid4().hex)
    try:
        temporary.write_bytes(data);temporary.chmod(mode);temporary.replace(target)
    finally:temporary.unlink(missing_ok=True)

def adopt(project: dict, report: dict, run_dir: Path, *, digest: str, selected: list[str], confirmed: bool) -> dict:
    if confirmed is not True or not isinstance(selected,list) or not selected or len(set(selected))!=len(selected):raise ValueError('请明确选择文件并确认应用')
    lock=_locks.setdefault(str(Path(project['root']).resolve()),threading.RLock())
    with lock:
        preview=adoption_preview(project,report,run_dir)
        if digest!=preview['digest']:raise ValueError('补丁预览已变化，请重新核对')
        known={c['file']:c for c in preview['changes']}
        if set(selected)!=set(known):raise ValueError('审查批准绑定完整补丁，请核对并采纳全部修改；部分修改需重新验证')
        record_path=run_dir/'adoption.json'
        if record_path.exists():raise ValueError('本次结果已有采纳记录，请先检查记录或回退')
        backups=run_dir/'adoption-before';backups.mkdir(mode=0o700)
        root=Path(project['root']);record={'status':'applying','project_id':project['id'],'files':[]}
        for name in selected:
            target=_relative(root,name);entry={'file':name,'before_sha256':known[name]['before_sha256'],'after_sha256':known[name]['after_sha256'],'mode':stat.S_IMODE(target.stat().st_mode) if target.exists() else 0o644}
            if target.exists():
                saved=backups/name;saved.parent.mkdir(parents=True,exist_ok=True,mode=0o700);saved.write_bytes(_read(target));saved.chmod(0o600)
            record['files'].append(entry)
        write_private(record_path,record);written=[]
        try:
            for item in record['files']:
                name=item['file'];target=_relative(root,name)
                if (sha(_read(target)) if target.exists() else None)!=item['before_sha256']:raise ValueError('文件在采纳期间变化：'+name)
                target.parent.mkdir(parents=True,exist_ok=True)
                if item['after_sha256'] is None:target.unlink()
                else:
                    _replace_bytes(target,_read(_relative(run_dir/'workspace',name)),item['mode'])
                written.append(item)
        except BaseException:
            record['status']='rolled_back'
            for item in reversed(written):
                target=_relative(root,item['file'])
                if (sha(_read(target)) if target.exists() else None)!=item['after_sha256']:
                    record['status']='recovery_required';continue
                try:
                    original=_read(_relative(backups,item['file'])) if item['before_sha256'] else None
                    if (sha(original) if original is not None else None)!=item['before_sha256']:raise ValueError('采纳备份已变化')
                    if original is None:target.unlink()
                    else:_replace_bytes(target,original,item['mode'])
                except (OSError,ValueError):record['status']='recovery_required'
            write_private(record_path,record);raise
        record['status']='applied';write_private(record_path,record);return record

def revert_adoption(project: dict, run_dir: Path, confirmed: bool) -> dict:
    if confirmed is not True:raise ValueError("请确认回退本次应用")
    with _locks.setdefault(str(Path(project["root"]).resolve()),threading.RLock()):
        path=run_dir/"adoption.json";record=json.loads(_read(path))
        if record.get("status")!="applied" or record.get("project_id")!=project["id"]:raise ValueError("没有可回退的应用记录")
        root=Path(project["root"]);before={};after={}
        for item in record["files"]:
            name=item["file"];target=_relative(root,name);data=_read(target) if target.exists() else None
            if (sha(data) if data is not None else None)!=item["after_sha256"]:raise ValueError("应用后文件已被修改，不能自动回退："+name)
            after[name]=data;original=_read(_relative(run_dir/"adoption-before",name)) if item["before_sha256"] else None
            if (sha(original) if original is not None else None)!=item["before_sha256"]:raise ValueError("采纳备份已变化，停止回退："+name)
            before[name]=original
        record["status"]="reverting";write_private(path,record);written=[]
        try:
            for item in record["files"]:
                name=item["file"];target=_relative(root,name)
                if (sha(_read(target)) if target.exists() else None)!=item["after_sha256"]:raise ValueError("文件在回退期间变化："+name)
                if before[name] is None:target.unlink()
                else:_replace_bytes(target,before[name],item["mode"])
                written.append(item)
        except BaseException:
            record["status"]="applied"
            for item in reversed(written):
                name=item["file"];target=_relative(root,name)
                try:
                    if (sha(_read(target)) if target.exists() else None)!=item["before_sha256"]:raise ValueError("回退后文件发生并发修改")
                    if after[name] is None:target.unlink()
                    else:_replace_bytes(target,after[name],item["mode"])
                except (OSError,ValueError):record["status"]="recovery_required"
            write_private(path,record);raise
        record["status"]="reverted";write_private(path,record);return record


def recovery_preview(project: dict, run_dir: Path) -> dict:
    record = json.loads(_read(run_dir / "adoption.json"))
    if record.get("project_id") != project["id"] or record.get("status") not in {"applying", "reverting", "recovery_required"}:
        raise ValueError("没有需要恢复的采纳或回退操作")
    files = []
    for item in record["files"]:
        target = _relative(Path(project["root"]), item["file"])
        current = sha(_read(target)) if target.exists() else None
        state = "before" if current == item["before_sha256"] else "after" if current == item["after_sha256"] else "conflict"
        detail = ""
        if state == "after" and item["before_sha256"] is not None:
            try:
                original = _read(_relative(run_dir / "adoption-before", item["file"]))
                if sha(original) != item["before_sha256"]: raise ValueError("采纳前备份已变化")
            except (OSError, ValueError) as exc:
                state, detail = "backup_error", str(exc)
        files.append({"file": item["file"], "state": state, "current_sha256": current, "detail": detail})
    recovery = {"files": files, "target": "before",
                "can_restore": any(f["state"] == "after" for f in files) or all(f["state"] == "before" for f in files)}
    recovery["digest"] = sha(json.dumps({"record": record, "files": files}, sort_keys=True).encode())
    return {"record": record, "recovery": recovery}


def recover_adoption(project: dict, run_dir: Path, *, digest: str, confirmed: bool) -> dict:
    if confirmed is not True: raise ValueError("请确认恢复到采纳前的文件版本")
    with _locks.setdefault(str(Path(project["root"]).resolve()), threading.RLock()):
        preview = recovery_preview(project, run_dir)
        if digest != preview["recovery"]["digest"]: raise ValueError("恢复状态已变化，请重新核对")
        record = preview["record"]; path = run_dir / "adoption.json"
        record["status"] = "reverting"
        write_private(path, record)
        errors = {}
        for item in record["files"]:
            name = item["file"]
            try:
                target = _relative(Path(project["root"]), name)
                current = sha(_read(target)) if target.exists() else None
                if current == item["before_sha256"]: continue
                if current != item["after_sha256"]: raise ValueError("文件有后续编辑，保持不动")
                original = _read(_relative(run_dir / "adoption-before", name)) if item["before_sha256"] is not None else None
                if (sha(original) if original is not None else None) != item["before_sha256"]:
                    raise ValueError("采纳前备份已变化，保持不动")
                if original is None: target.unlink()
                else: _replace_bytes(target, original, item["mode"])
            except (OSError, ValueError) as exc:
                errors[name] = str(exc)
        record["status"] = "recovery_required" if errors else "reverted"
        record["recovery_errors"] = errors
        write_private(path, record)
        return record
