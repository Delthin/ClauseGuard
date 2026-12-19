"""Loopback workbench for bounded static-form inputs and real evidence."""
import asyncio
import copy
import subprocess
import sys
from contextlib import asynccontextmanager
import json
from pathlib import Path
from uuid import uuid4
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .agent import _blocking, run_audit, utcnow
from .paired import compare_sample, retained_version, rerun_retained, clause_coverage
from .sandbox import SandboxError
from .config import PACKAGE_ROOT, ModelSettings
from .inputs import DEFAULT_BUNDLE, load_bundle
from .preparation import bundle_digest, input_preview, prepare_input, restore_inputs, save_review
from .reporting import write_report
from .projects import (load_projects, public_project, prepare_repository, compare_runs,
                       adoption_preview, adopt, revert_adoption, recovery_preview, recover_adoption, write_private, sha)


class RunInput(BaseModel):
    model_config = {"extra": "forbid"}
    mode: Literal["live", "replay"] = "live"
    resume_from: str | None = Field(default=None, pattern="^[a-f0-9]{32}$")
    case_id: str | None = Field(default=None, pattern="^[a-z][a-z0-9-]{0,63}$")


def _record_object(path: Path) -> dict:
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
        raise ValueError('保存记录必须是普通文件')
    info = path.stat()
    if info.st_nlink != 1 or info.st_size > 64 * 1024 * 1024:
        raise ValueError('保存记录超出限制')
    def invalid_constant(value):
        raise ValueError("保存记录包含无效数值")
    value = json.loads(path.read_bytes(), parse_constant=invalid_constant)
    if not isinstance(value, dict):
        raise ValueError('保存记录须为 JSON 对象')
    return value

def _saved_report(path: Path, case_id: str) -> dict:
    report = _record_object(path)
    if report.get('schema_version') != '2.0' or report.get('case_id') != case_id or report.get('input_profile') not in {'html-form-labels','web-accessibility','source-review'}:
        raise ValueError('保存报告版本或输入不匹配')
    for key in ('agent', 'repository', 'standard', 'summary', 'verification', 'independent', 'collaboration'):
        if key in report and not isinstance(report[key], dict):
            raise ValueError('保存报告结构不完整')
    for key in ('findings', 'changes', 'timeline'):
        if not isinstance(report.get(key, []), list) or any(not isinstance(v, dict) for v in report.get(key, [])):
            raise ValueError('保存报告列表不完整')
    if not isinstance(report.get('agent'), dict) or not isinstance(report.get('repository'), dict) or not isinstance(report.get('standard'), dict):
        raise ValueError('保存报告缺少来源或模型记录')
    return report

def create_app(output_root: Path | None = None, *, replay_root: Path | None = None,
               bundle_path: Path | None = None) -> FastAPI:
    output_root = (output_root or Path.cwd() / "outputs").resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    replay_root = replay_root or PACKAGE_ROOT / "fixtures" / "recordings"
    model_error = ""
    try:
        settings = ModelSettings.from_env()
    except (ValueError, OSError) as exc:
        model_error = str(exc) if isinstance(exc, ValueError) else "无法读取当前目录的模型配置"
        settings = ModelSettings(model="", api_base="", api_key="")
    showcase_paths = sorted((PACKAGE_ROOT / 'fixtures' / 'showcases').glob('*/bundle.json'))
    default_bundle = load_bundle(bundle_path or PACKAGE_ROOT / 'fixtures' / 'showcases' / 'cn-ledger' / 'bundle.json')
    cases, bundles, reviews = {}, {}, {}
    input_store = output_root / '_inputs'
    project_store = output_root / '_projects'
    projects = {p['id']:p for p in load_projects(project_store)}
    def register(item, review=None):
        managed = review is not None
        key = item['case']['id']
        if key in bundles and bundle_digest(bundles[key]) != bundle_digest(item):
            raise ValueError('输入 ID 冲突')
        bundles[key] = item
        review = review or {'digest': bundle_digest(item), 'confirmed': True}
        reviews[key] = review
        cases[key] = {**item['case'], 'standard': item['standard'], 'repository': item['repository'],
                      'confirmed': review.get('confirmed') is True,
                      'prepared': managed}
    examples = {}
    for path in showcase_paths:
        bundle = load_bundle(path)
        register(bundle)
        if (path.parent / "retest.json").is_file():
            examples[bundle["case"]["id"]] = bundle
    register(load_bundle(DEFAULT_BUNDLE))
    register(default_bundle)
    input_notices = []
    for item, review in restore_inputs(input_store):
        if item is None:
            input_notices.append(review)
            continue
        register(item, review)
        if review.get("recovery_notice"):
            input_notices.append(review["recovery_notice"])
    tasks: dict[str, asyncio.Task] = {}

    @asynccontextmanager
    async def lifespan(app):
        yield
        pending = list(tasks.values())
        for task in pending:
            if not task.cancelling():
                task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    app = FastAPI(title="ClauseGuard", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
    runs: dict[str, dict] = {}
    active: str | None = None
    restored = []
    for state_file in output_root.glob('*/state.json'):
        try:
            state = _record_object(state_file)
            if state.get('id') != state_file.parent.name or not isinstance(state.get('case_id'), str):
                raise ValueError('保存运行标识不匹配')
            if state.get('mode') not in {'live', 'replay'} or state.get('status') not in {'running', 'queued', 'completed', 'failed'}:
                raise ValueError('保存运行状态不完整')
            if not isinstance(state.get('events'), list) or any(not isinstance(e, dict) for e in state['events']):
                raise ValueError('保存事件不完整')
            if not isinstance(state.get('created_at'), str):
                raise ValueError('保存时间不完整')
            interrupted = state['status'] in {'running', 'queued'}
            if interrupted:
                state.update(status='failed', error='上一次服务中断，已保存进度可继续审查')
            checkpoint = state_file.parent / 'checkpoint.json'
            report_path = checkpoint if interrupted and checkpoint.exists() else state_file.parent / 'report.json'
            if state['status'] in {'completed', 'failed'}:
                try:
                    state['report'] = _saved_report(report_path, state['case_id'])
                except (OSError, ValueError):
                    state.pop('report', None)
                    state['recovery_error'] = '本次没有可读取的报告数据，已有文件已保留；可查看仍可用的交付文件，或重新运行项目。'
            if state['case_id'] not in cases:
                report = state.get('report')
                if report is None:
                    raise ValueError('原输入和保存报告均不可恢复')
                cases[state['case_id']] = {'id':state['case_id'], 'name':str(report['repository'].get('name',state['case_id']))[:200],
                    'description':'输入快照不可用；可以回放和查看已有结果，重新准备后才能实时审查。',
                    'task':'', 'standard':report['standard'], 'repository':report['repository'],
                    'prepared':False, 'confirmed':False, 'input_available':False}
            restored.append(state)
        except (ValueError, KeyError, TypeError, OSError):
            input_notices.append({'kind':'run', 'id':state_file.parent.name, 'name':'保存的运行记录',
                'message':'有运行记录无法恢复，原始文件已保留；其他项目仍可使用。', 'can_confirm':False})
    previous_by_project = {}
    for state in sorted(restored, key=lambda value:value['created_at']):
        runs[state['id']] = state
        report = state.get('report', {})
        project_id = report.get('repository', {}).get('project_id')
        if project_id and state['mode'] == 'live' and state['status'] == 'completed' and report.get('outcome') in {'verified', 'no_findings', 'reviewed'}:
            previous = previous_by_project.get(project_id)
            report['comparison'] = compare_runs(report, previous, current_bundle=bundles.get(report['case_id']),
                previous_bundle=bundles.get(previous['case_id']) if previous else None)
            previous_by_project[project_id] = report

    def save(state: dict):
        path = output_root / state["id"] / "state.json"
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps({k: v for k, v in state.items() if k not in {"report", "preview"}},
                                        ensure_ascii=False, indent=2))
        temporary.replace(path)

    def recording(case_id):
        candidates = []
        path = replay_root / case_id / 'report.json'
        if path.is_file():
            try:
                candidates.append(_saved_report(path, case_id))
            except (ValueError, OSError):
                pass
        candidates += [v['report'] for v in reversed(list(runs.values())) if v.get('case_id') == case_id and v.get('report')]
        for report in candidates:
            if not isinstance(report, dict) or not isinstance(report.get('agent'), dict):
                continue
            agent = report.get('agent', {})
            if (report.get('schema_version') == '2.0' and report.get('case_id') == case_id
                    and report.get('input_profile') in {'html-form-labels','web-accessibility','source-review'}
                    and (agent.get('mode') == 'live' or agent.get('recorded_mode') == 'live')
                    and agent.get('completed') is True):
                return report
        return None

    async def bounded_body(request, maximum):
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > maximum:
                raise HTTPException(413, '输入请求过大')
            body.extend(chunk)
        return body

    async def bounded_json(request, maximum=13 * 1024 * 1024):
        body = await bounded_body(request, maximum)
        try:
            data = json.loads(body)
        except (ValueError, UnicodeError):
            raise HTTPException(422, '请输入有效的 JSON 数据')
        if not isinstance(data, dict):
            raise HTTPException(422, '请求须为对象')
        return data

    @app.post("/api/documents/pdf")
    async def preview_pdf(request: Request):
        body = await bounded_body(request, 8 * 1024 * 1024)
        if not body.startswith(b"%PDF-"):
            raise HTTPException(422, "文件不是 PDF，请检查格式。")
        try:
            proc = await asyncio.to_thread(
                subprocess.run, [sys.executable, "-I", "-B", str(Path(__file__).with_name("pdf_text.py"))],
                input=body, capture_output=True, timeout=15, check=True, env={},
            )
            preview = json.loads(proc.stdout)
        except (subprocess.SubprocessError, ValueError, OSError):
            raise HTTPException(422, "无法提取 PDF 正文，请检查文件或选取较短的章节。")
        if "error" in preview:
            raise HTTPException(422, preview["error"])
        return preview

    @app.post('/api/inputs/prepare', status_code=201)
    async def prepare(request: Request):
        data = await bounded_json(request)
        try:
            item, review = prepare_input(data, input_store)
            register(item, review)
            return input_preview(item, review)
        except (ValueError, TypeError, UnicodeError) as exc:
            raise HTTPException(422, str(exc))

    @app.get('/api/inputs/{case_id}')
    async def prepared_input(case_id: str):
        if case_id not in bundles or not cases[case_id]['prepared']:
            raise HTTPException(404, '准备记录不存在')
        return input_preview(bundles[case_id], reviews[case_id])

    @app.get('/api/inputs/{case_id}/edit')
    async def edit_input(case_id: str):
        if case_id not in bundles or not cases[case_id]['prepared']:
            raise HTTPException(404, '准备记录不存在')
        try:
            bundle = load_bundle(input_store / case_id / 'bundle.json')
            if bundle_digest(bundle) != reviews[case_id]['digest']: raise ValueError('保存输入已改变')
            standard = bundle['standard']; verification = bundle['verification']
            extra = next((r for r in standard.get('evidence_needed', []) if r.get('classification') == 'evidence_required'), {})
            return {'name': bundle['case']['name'], 'repository_url': bundle['repository'].get('url', ''),
                'profile': verification['profile'], 'rule_ids': [r['id'] for r in standard.get('requirements', [])],
                'files': [{'path': name, 'content': (bundle['root'] / name).read_text()} for name in (bundle['files'] if verification['profile'] == 'source-review' else verification['targets'])],
                'requirements_document': standard.get('document'), 'project_test': verification.get('project_test'),
                'legal_preset': 'eu-public-web' if standard.get('legal_context') else 'none',
                'source_url': extra.get('source_url', ''), 'clause_text': extra.get('text', ''),
                'scenario': standard.get('assessment_plan', {}).get('scenario', '')}
        except (OSError, ValueError) as exc: raise HTTPException(409, str(exc))

    @app.post('/api/inputs/{case_id}/confirm')
    async def confirm_input(case_id: str, request: Request):
        if case_id not in bundles or not cases[case_id]['prepared']:
            raise HTTPException(404, '准备记录不存在')
        data = await bounded_json(request, 4096)
        try:
            item = load_bundle(input_store / case_id / 'bundle.json')
        except (ValueError, OSError):
            raise HTTPException(409, '输入已变更，请重新准备')
        digest = bundle_digest(item)
        if data.get('confirmed') is not True or data.get('digest') != digest:
            raise HTTPException(409, '请确认当前版本的检查范围')
        review = {'digest': digest, 'confirmed': True}
        save_review(input_store / case_id, review)
        register(item, review)
        return input_preview(item, review)

    @app.middleware("http")
    async def local_mutations(request: Request, call_next):
        if request.method == "POST":
            if request.headers.get("sec-fetch-site") == "cross-site":
                return JSONResponse({"detail": "拒绝跨站运行请求"}, status_code=403)
            origin = request.headers.get("origin")
            if origin and origin != str(request.base_url).rstrip("/"):
                return JSONResponse({"detail": "拒绝跨站运行请求"}, status_code=403)
        response = await call_next(request)
        if not request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.get("/api/config")
    async def config():
        from .browser import catalog, browser_status, COMMON_RULES
        from .collaboration import ROLES
        from .sandbox import sandbox_status
        sandbox = sandbox_status()
        available_cases = []
        for key, case in cases.items():
            saved = recording(key)
            findings = saved.get("findings") if saved else None
            available_cases.append({**case, "replay_available": saved is not None,
                "paired_available": key in examples,
                "recorded_findings": len(findings) if findings is not None else None,
                "recorded_finding_title": findings[0].get("title", "") if findings else ""})
        return {
            "repository": copy.deepcopy(default_bundle["repository"]),
            "standard": copy.deepcopy(default_bundle["standard"]),
            "cases": available_cases,
            "default_case": default_bundle["case"]["id"], "sandbox": sandbox,
            "projects": [public_project(p) for p in projects.values()],
            "rule_catalog": catalog(), "default_rules": COMMON_RULES, "browser": browser_status(),
            "collaboration": {"version": "1.0", "strategy": "sequential-review", "roles": copy.deepcopy(list(ROLES)),
                              "max_repair_retries": 1},
            "live_available": settings.available,
            "model_configured": settings.available,
            "live_disabled_reason": model_error or ("请在当前目录配置模型密钥后重新启动" if not settings.available else ""),
            "input_notices": [n for n in input_notices if not reviews.get(n["id"], {}).get("confirmed")],
            "replay_available": any(case["replay_available"] for case in available_cases),
            "default_mode": "live" if settings.available else "replay",
        }

    @app.get('/api/projects')
    async def project_list():
        return [public_project(p) for p in projects.values()]

    @app.get('/api/projects/{project_id}')
    async def project_get(project_id: str):
        if project_id not in projects:raise HTTPException(404,'项目不存在')
        return {**public_project(projects[project_id]),'configuration':projects[project_id]['options']}

    async def prepare_project(request: Request, project_id: str | None = None):
        data = await bounded_json(request, 128 * 1024)
        if project_id is not None and project_id not in projects:
            raise HTTPException(404, '项目不存在')
        try:
            project, item, review = await asyncio.to_thread(prepare_repository, data, input_store, project_store, projects.get(project_id))
            projects[project['id']] = project; register(item, review)
            return {**input_preview(item, review), 'project':public_project(project)}
        except (ValueError, TypeError, OSError, UnicodeError) as exc:
            raise HTTPException(422, str(exc))

    @app.post('/api/projects', status_code=201)
    async def project_add(request: Request):
        return await prepare_project(request)

    @app.post('/api/projects/{project_id}/refresh', status_code=201)
    async def project_refresh(project_id: str, request: Request):
        return await prepare_project(request, project_id)

    @app.get('/api/runs')
    async def run_list(project_id: str | None = None, limit: int = 50):
        if not 1 <= limit <= 100: raise HTTPException(422, '历史列表每页 1 至 100 条')
        items=[]
        for state in reversed(list(runs.values())):
            report=state.get('report', {}); repository=report.get('repository', {})
            identity=state.get('project_id') or repository.get('project_id')
            if project_id and identity!=project_id: continue
            items.append({k:v for k,v in {**state, 'project_id':identity, 'name':repository.get('name',state.get('case_id')),
                'outcome':report.get('outcome'), 'summary':report.get('summary'), 'version':repository.get('version'),
                'comparison':report.get('comparison')}.items() if k not in {'report','events','preview'}})
            if len(items)>=limit:break
        return items

    @app.get('/api/runs/{run_id}/clauses')
    async def clause_decisions(run_id: str):
        if run_id not in runs:raise HTTPException(404,'运行不存在')
        path=output_root/run_id/'clause-decisions.json'
        return _record_object(path) if path.exists() else {'decisions':{}}

    @app.post('/api/runs/{run_id}/clauses/{requirement_id}')
    async def clause_decide(run_id: str, requirement_id: str, request: Request):
        if run_id not in runs or runs[run_id]['status'] in {'queued','running'}:raise HTTPException(409,'请等待审查完成')
        report=runs[run_id].get('report',{});document=report.get('standard',{}).get('document',{})
        if requirement_id not in {r['id'] for r in document.get('requirements',[])}:raise HTTPException(404,'条款不存在')
        data=await bounded_json(request,16384)
        if data.get('confirmed') is not True or data.get('document_sha256')!=document.get('sha256') or data.get('decision') not in {'accept_observation','accept_remediation','request_changes','needs_evidence','not_applicable'}:
            raise HTTPException(422,'请确认当前文档版本、处理意见和理由')
        reason=data.get('reason')
        if not isinstance(reason,str) or not reason.strip() or len(reason.encode())>8000:raise HTTPException(422,'请填写具体复核理由')
        path=output_root/run_id/'clause-decisions.json';record=_record_object(path) if path.exists() else {'document_sha256':document['sha256'],'decisions':{}}
        record['decisions'][requirement_id]={'decision':data['decision'],'reason':reason.strip(),'reviewed_at':utcnow(),
            'source_version':report.get('repository',{}).get('version'),'reviewer':'local user'}
        record.setdefault('events',[]).append({'requirement_id':requirement_id,**record['decisions'][requirement_id]})
        if len(record['events'])>128:raise HTTPException(409,'本轮人工复核记录已达到上限，请建立新审查版本')
        write_private(path,record)
        import copy
        reviewed=copy.deepcopy(report);reviewed['human_decisions']=record
        reviewed['summary']['clauses_pending']=sum(record['decisions'].get(r['id'],{}).get('decision') not in {'accept_observation','accept_remediation','not_applicable'} for r in document['requirements'])
        write_report(reviewed,output_root/run_id/'reviewed')
        return record

    @app.get('/api/runs/{run_id}/reviewed/{artifact}')
    async def reviewed_artifact(run_id: str, artifact: str):
        if run_id not in runs or artifact not in {'report.html','report.json'}:raise HTTPException(404,'文件不存在')
        path=output_root/run_id/'reviewed'/artifact
        if not path.is_file() or path.is_symlink():raise HTTPException(404,'尚未保存人工复核结果')
        return FileResponse(path,filename='reviewed-'+artifact)

    def managed_result(run_id):
        if run_id not in runs:raise HTTPException(404, '运行记录不存在')
        if runs[run_id].get('mode')!='live':raise HTTPException(409,'请从原始实时运行采纳补丁，回放保持只读')
        report=runs[run_id].get('report', {})
        project_id=report.get('repository',{}).get('project_id')
        if project_id not in projects:raise HTTPException(409, '此结果没有接入可采纳的本地仓库')
        return projects[project_id], report, output_root/run_id

    @app.post("/api/cases/{case_id}/compare")
    async def compare_example(case_id: str, request: Request):
        nonlocal active
        if case_id not in examples:
            raise HTTPException(404, "此案例没有可在本机复测的预置版本")
        data = await bounded_json(request, 1024)
        if data != {"confirmed":True} or data.get("confirmed") is not True:
            raise HTTPException(422, "请确认在隔离环境执行内置样例")
        if active is not None:
            raise HTTPException(409, "请等待当前运行结束")
        example = examples[case_id]
        active = "paired"
        try:
            report = _saved_report(PACKAGE_ROOT / "fixtures/recordings" / case_id / "report.json", case_id)
            changed = _record_object(example["root"].parent / "retest.json")
            pair = await _blocking(compare_sample, example, report, output_root, changed)
            return {"paired":pair, "coverage":clause_coverage(report,pair), "tested_at": utcnow()}
        except (ValueError, KeyError, OSError, SandboxError) as exc:
            raise HTTPException(409, "未完成真实复测：" + str(exc)) from exc
        finally:
            active = None

    @app.get("/api/runs/{run_id}/retained")
    async def preview_retained(run_id: str):
        project,report,directory = managed_result(run_id)
        try:
            facts, _ = await asyncio.to_thread(retained_version, project, report, directory)
            return facts
        except (OSError, ValueError, KeyError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/runs/{run_id}/retained")
    async def test_retained(run_id: str, request: Request):
        nonlocal active
        request_data = await bounded_json(request,1024)
        if request_data.get("confirmed") is not True:
            raise HTTPException(422, "请先核对当前版本和保留用例")
        project,report,directory = managed_result(run_id)
        if active is not None:
            raise HTTPException(409, "请等待当前运行结束")
        active = "paired"
        try:
            version, files = await _blocking(retained_version, project, report, directory)
            if request_data.get("digest") != version["digest"]:
                raise HTTPException(409, "工作区已变化，请刷新版本后再运行")
            result = await _blocking(rerun_retained, directory, report, version, files)
            result["tested_at"] = utcnow()
            location = directory / "rechecks"
            location.mkdir(exist_ok=True, mode=0o700)
            write_private(location / (uuid4().hex + ".json"), result)
            return result
        except (ValueError, OSError, KeyError, SandboxError) as exc:
            raise HTTPException(409, "已保留用例未完成复测：" + str(exc)) from exc
        finally:
            active = None

    @app.get('/api/runs/{run_id}/adoption')
    async def adoption_get(run_id: str):
        project, report, directory = managed_result(run_id)
        path=directory/'adoption.json'
        try:
            if not path.exists(): return adoption_preview(project, report, directory)
            record = _record_object(path)
            if record.get('status') in {'applying', 'reverting', 'recovery_required'}:
                return recovery_preview(project, directory)
            payload = {"record":record}
            if record.get("status") == "applied":
                saved = sorted((directory/"rechecks").glob("*.json"), key=lambda p:p.stat().st_mtime_ns)
                if saved:
                    payload["last_check"] = _record_object(saved[-1])
            return payload
        except (ValueError,OSError) as exc:raise HTTPException(409,str(exc))

    @app.post('/api/runs/{run_id}/adoption')
    async def adoption_apply(run_id: str, request: Request):
        if active is not None:raise HTTPException(409, '请等待当前审查结束后采纳补丁')
        data=await bounded_json(request,16384); project,report,directory=managed_result(run_id)
        try:
            return await asyncio.to_thread(adopt,project,report,directory,digest=data.get('digest'),selected=data.get('files'),confirmed=data.get('confirmed'))
        except (ValueError,TypeError,OSError) as exc:raise HTTPException(409,str(exc))

    @app.post('/api/runs/{run_id}/adoption/revert')
    async def adoption_revert(run_id: str, request: Request):
        if active is not None:raise HTTPException(409, '请等待当前审查结束后回退补丁')
        data=await bounded_json(request,4096); project,report,directory=managed_result(run_id)
        try:return await asyncio.to_thread(revert_adoption,project,directory,data.get('confirmed'))
        except (ValueError,TypeError,OSError) as exc:raise HTTPException(409,str(exc))

    @app.post("/api/runs/{run_id}/adoption/recover")
    async def adoption_recover(run_id: str, request: Request):
        if active is not None: raise HTTPException(409, "请等待当前审查结束后恢复文件")
        data = await bounded_json(request, 4096)
        project, report, directory = managed_result(run_id)
        try:
            return await asyncio.to_thread(recover_adoption, project, directory,
                digest=data.get("digest"), confirmed=data.get("confirmed"))
        except (ValueError, OSError) as exc: raise HTTPException(409, str(exc))

    @app.get("/api/runs/latest")
    async def latest():
        if not runs:
            raise HTTPException(404, "还没有运行记录")
        return next(reversed(runs.values()))

    @app.get("/api/runs/{run_id}")
    async def get_run(run_id: str):
        if run_id not in runs:
            raise HTTPException(404, "运行记录不存在")
        return runs[run_id]

    @app.post("/api/runs", status_code=202)
    async def start(payload: RunInput):
        nonlocal active
        payload.case_id = payload.case_id or default_bundle['case']['id']
        if payload.case_id not in cases:
            raise HTTPException(422, '未知审阅输入')
        if payload.mode == 'live' and payload.case_id not in bundles:
            raise HTTPException(409, '原始输入快照不可用，请重新准备；已有结果仍可回放和下载')
        if payload.mode == 'live' and cases[payload.case_id]['prepared']:
            if reviews[payload.case_id].get('confirmed') is not True:
                raise HTTPException(409, '请先确认新输入的检查范围')
            try:
                fresh = load_bundle(input_store / payload.case_id / 'bundle.json')
            except (ValueError, OSError):
                raise HTTPException(409, '输入已变更，请重新准备并确认')
            if bundle_digest(fresh) != reviews[payload.case_id]['digest']:
                raise HTTPException(409, '输入已变更，请重新准备并确认')
            register(fresh, reviews[payload.case_id])
        review_feedback = []
        if payload.resume_from:
            previous = runs.get(payload.resume_from)
            if (payload.mode != "live" or not previous or previous["status"] not in {"failed", "completed"}
                    or previous["mode"] != "live" or previous["case_id"] != payload.case_id
                    or bundles[payload.case_id]["verification"]["profile"] != "source-review"):
                raise HTTPException(409, "只能继续相同确认输入的未完成源码审查")
            try:
                directory = output_root / payload.resume_from
                checkpoint = directory / "checkpoint.json"
                saved = _saved_report(checkpoint if checkpoint.exists() else directory / "report.json", payload.case_id)
                inherited = saved.get("continuation", previous.get("report", {}).get("continuation", {})).get("review_feedback", [])
                feedback = {item["requirement_id"]: item for item in inherited} if previous["status"] == "failed" else {}
                decisions = directory / "clause-decisions.json"
                if decisions.exists():
                    record = _record_object(decisions)
                    document = saved["standard"].get("document", {})
                    if record.get("document_sha256") != document.get("sha256") or not isinstance(record.get("decisions"), dict):
                        raise ValueError("人工意见与当前条款不匹配")
                    known = {item["id"] for item in document.get("requirements", [])}
                    for key, item in record["decisions"].items():
                        if key not in known or not isinstance(item, dict) or item.get("source_version") != saved["repository"].get("version"):
                            raise ValueError("人工意见与当前源码不匹配")
                        feedback.pop(key, None)
                        if item.get("decision") == "request_changes":
                            reason = item.get("reason")
                            if not isinstance(reason, str) or not reason.strip() or len(reason.encode()) > 8000:
                                raise ValueError("人工整改理由无效")
                            feedback[key] = {"requirement_id": key, "reason": reason}
                review_feedback = list(feedback.values())
                if previous["status"] == "completed" and not review_feedback:
                    raise ValueError("已完成审查需先保存具体整改意见，再继续整改")
            except (OSError, ValueError) as exc:
                raise HTTPException(409, str(exc)) from exc
        if active is not None:
            raise HTTPException(409, "已有任务运行中，请等待完成")
        if payload.mode == "live":
            from .sandbox import sandbox_status
            if not settings.available:
                raise HTTPException(400, "实时模式尚未配置模型，请填写 .env；也可明确选择真实运行回放")
            sandbox = sandbox_status()
            verification = bundles[payload.case_id]["verification"]
            if (verification["profile"] != "source-review" or verification.get("project_test")) and not sandbox["available"]:
                raise HTTPException(400, "执行沙盒不可用：" + sandbox["reason"])
        recorded = recording(payload.case_id) if payload.mode == "replay" else None
        if payload.mode == "replay" and recorded is None:
            raise HTTPException(400, "该案例尚无可用的真实运行回放")
        run_id = uuid4().hex
        state = {"id": run_id, "status": "queued", "mode": payload.mode, "case_id": payload.case_id,
                 "created_at": utcnow(), "events": []}
        state["project_id"] = cases[payload.case_id]["repository"].get("project_id")
        if payload.resume_from: state["resume_from"] = payload.resume_from
        runs[run_id] = state
        save(state)
        if recorded is not None:
            report = copy.deepcopy(recorded)
            report["agent"].update(mode="replay", recorded_mode="live")
            if report.get("input_profile") == "source-review":
                report["clause_coverage"] = clause_coverage(report)
            report["presentation"] = {"mode": "replay", "recorded_at": recorded["generated_at"],
                                      "note": "查看一次已完成的真实模型运行，本次未调用模型或重新执行测试。"}
            write_report(report, output_root / run_id)
            state.update(status="completed", report=report, events=report.get("timeline", []))
            save(state)
            return {"id": run_id}
        active = run_id

        async def execute():
            nonlocal active
            state["status"] = "running"
            save(state)

            def on_event(event):
                event = dict(event)
                preview = event.pop("preview", None)
                if preview is not None:
                    state["preview"] = preview
                state["events"].append(event)
                save(state)
            try:
                if state.get('cancel_requested'):
                    raise asyncio.CancelledError
                report = await run_audit(output_root / run_id, bundle=bundles[payload.case_id],
                                         on_event=on_event, settings=settings,
                                         **({"resume_from": output_root / payload.resume_from, "review_feedback": review_feedback} if payload.resume_from else {}))
                project_id = report.get("repository", {}).get("project_id")
                if project_id:
                    previous = next((s["report"] for s in reversed(list(runs.values()))
                        if s["id"] != run_id and s.get("mode") == "live" and s.get("report", {}).get("agent", {}).get("completed")
                        and s["report"].get("repository", {}).get("project_id") == project_id), None)
                    if report.get("agent", {}).get("completed"):
                        report["comparison"] = compare_runs(report, previous, current_bundle=bundles.get(report["case_id"]),
                            previous_bundle=bundles.get(previous["case_id"]) if previous else None)
                    write_report(report, output_root / run_id)
                state["report"] = report
                state["events"] = report.get("timeline", state["events"])
                state.pop("preview", None)
                state["status"] = "failed" if report.get("outcome") == "failed" else "completed"
                if report.get("error"):
                    state["error"] = report["error"]
            except asyncio.CancelledError:
                state.update(status="failed", error="任务已取消，已有证据已保留" if state.get("cancel_requested")
                             else "服务关闭，本次任务已中断")
                raise
            except Exception as exc:
                state.update(status="failed", error=settings.redact(f"{type(exc).__name__}: {exc}"))
            finally:
                # A partial report remains downloadable after failure or shutdown.
                report_path = output_root / run_id / "report.json"
                if "report" not in state and report_path.is_file():
                    state["report"] = json.loads(report_path.read_text())
                state.pop("preview", None)
                active = None
                save(state)
        task = asyncio.create_task(execute())
        tasks[run_id] = task
        task.add_done_callback(lambda _: tasks.pop(run_id, None))
        return {"id": run_id}

    @app.post("/api/runs/{run_id}/cancel", status_code=202)
    async def cancel(run_id: str):
        if run_id not in runs:
            raise HTTPException(404, "运行记录不存在")
        state = runs[run_id]
        task = tasks.get(run_id)
        if state["status"] not in {"queued", "running"} or task is None:
            raise HTTPException(409, "本次任务已结束")
        if not state.get("cancel_requested"):
            state["cancel_requested"] = True
            save(state)
            # A queued task must enter execute() to save its terminal state.
            # Repeated cancellation must not interrupt cleanup already in progress.
            if state["status"] == "running":
                task.cancel()
        return {"id": run_id}

    @app.get("/api/runs/{run_id}/artifacts/{name}")
    async def artifact(run_id: str, name: str):
        if run_id not in runs or name not in {"report.html", "report.json", "changes.patch", "trace.json"}:
            raise HTTPException(404, "产物不存在")
        if runs[run_id]["status"] not in {"completed", "failed"}:
            raise HTTPException(409, "本次任务尚未结束")
        if name == "report.json" and runs[run_id].get("recovery_error"):
            raise HTTPException(409, runs[run_id]["recovery_error"])
        path = output_root / run_id / name
        if not path.is_file():
            raise HTTPException(404, "产物不存在")
        media_type = {"report.html": "text/html", "report.json": "application/json",
                      "trace.json": "application/json", "changes.patch": "text/plain"}[name]
        return FileResponse(path, media_type=media_type, filename=name,
                            content_disposition_type="inline" if name.endswith(".html") else "attachment")

    app.mount("/", StaticFiles(directory=PACKAGE_ROOT / "web", html=True), name="workbench")
    return app
