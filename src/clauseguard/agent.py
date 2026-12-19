"""Four real openJiuwen agents with permission-scoped, evidence-bound handoffs.

The host coordinates stages and checks facts. It is not a fifth model agent.
All live inputs use reviewed static-form bundles.
"""
from __future__ import annotations

import asyncio
import copy
import json
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from typing import Callable
from uuid import uuid4

from .collaboration import COMMON_PROMPT, PROMPTS, ROLE_BY_ID, ROLES, EVIDENCE_SECTIONS, Collaboration
from .config import ModelSettings
from .inputs import DEFAULT_BUNDLE, load_bundle
from .reporting import write_report
from .projects import write_private


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _blocking(fn, *args, **kwargs):
    """Cancellation waits for the bounded worker to reap its owned processes."""
    task = asyncio.create_task(asyncio.to_thread(fn, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        cancel = getattr(getattr(fn, '__self__', None), 'cancel', None)
        if callable(cancel):
            cancel()
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not task.cancelled():
            task.exception()
        raise


def _tool_definitions():
    text = {'type': 'string'}
    line_args = {'path': text, 'offset': {'type': 'integer', 'minimum': 1},
                 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 1024, 'description': '默认512行；实际页大小仍受32 KiB输出上限约束'},
                 'column': {'type': 'integer', 'minimum': 0, 'description': '长行续读的字符偏移，使用返回的next_unread_column'}}
    finding = {'type': 'object', 'properties': {
        'requirement_id': text, 'title': text,
        'severity': {'type': 'string', 'enum': ['high', 'medium', 'low']},
        'file': text, 'line_start': {'type': 'integer'}, 'line_end': {'type': 'integer'},
        'explanation': text, 'remediation': text,
        'command_ids': {'type': 'array', 'items': text}},
        'required': ['requirement_id', 'title', 'severity', 'file', 'line_start', 'line_end',
                     'explanation', 'remediation'], 'additionalProperties': False}
    issue = {'type': 'object', 'properties': {'finding_id': text, 'detail': text},
             'required': ['finding_id', 'detail'], 'additionalProperties': False}
    narrative_finding = {'type': 'object', 'properties': {
        'finding_id': text, 'explanation': text, 'command_ids': {'type': 'array', 'items': text}},
        'required': ['finding_id', 'explanation', 'command_ids'], 'additionalProperties': False}
    definitions = [
        ('list_files', '列出工作区文件与只读 standard.json。大仓库按 next_offset 续读，或指定子目录、搜索关键字定位。', {'path': {**text, 'default': '.'}, 'offset': {'type': 'integer', 'minimum': 0}}, []),
        ('read_file', '读取当前标准、源码或测试，返回真实行号。', line_args, ['path']),
        ('read_baseline', '读取不可修改的原始源码；用来独立对照补丁。', line_args, ['path']),
        ('search_text', '字面搜索当前工作区文本与行号。', {'query': text, 'path': {**text, 'default': '.'}}, ['query']),
        ('write_file', '把你生成的源码或新增测试写入工作区副本。', {'path': text, 'content': text}, ['path', 'content']),
        ('replace_text', '精确替换文件内唯一匹配的文本。',
         {'path': text, 'old_text': text, 'new_text': text}, ['path', 'old_text', 'new_text']),
        ('run_command', '在禁网沙盒运行参数数组；runtime 可为 python 或 node（仅 --test），例如 ["-m","unittest","discover","-v"]。',
         {'arguments': {'type': 'array', 'items': text}, 'runtime': {'type':'string','enum':['python','node']}}, ['arguments']),
        ('record_clause_assessment', '对导入的版本化条款逐项给出源码证据、适用性与待补资料，由用户最终确认。',
         {'requirement_id':text,'applicability':{'type':'string','enum':['applicable','not_applicable','needs_context']},
          'summary':text,'sources':{'type':'array','items':{'type':'object','properties':{'file':text,'line_start':{'type':'integer'},'line_end':{'type':'integer'}},'required':['file','line_start','line_end'],'additionalProperties':False}},
          'missing_evidence':{'type':'array','items':text}}, ['requirement_id','applicability','summary','sources','missing_evidence']),
        ('record_finding', '记录有原始源码和标准条款依据的真实发现，不提交验证结论。', {'finding': finding}, ['finding']),
        ('record_disposition', '逐项记录真实问题的处置，并关联本轮实际修改文件；宿主绑定文件版本供独立复核。',
         {'finding_id':text, 'status':{'type':'string','enum':['addressed','retained','needs_decision']},
          'summary':text, 'changed_files':{'type':'array','items':text}}, ['finding_id','status','summary','changed_files']),
        ('read_evidence', '读取宿主保存的交接证据；大列表可用 offset/limit 分页，截断会明确标记。',
         {'section': {'type': 'string', 'enum': ['audit', 'changes', 'verification', 'commands', 'review', 'browser']},
          'offset': {'type': 'integer', 'minimum': 0}, 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 16}}, ['section']),
        ('submit_review', '依据当前源码、diff 和真实宿主结果提交独立审查决定。',
         {'decision': {'type': 'string', 'enum': ['approve', 'request_changes', 'insufficient_evidence']},
          'summary': text, 'issues': {'type': 'array', 'items': issue}}, ['decision', 'summary', 'issues']),
        ('submit_report', '提交有真实引用的报告说明；不能修改发现数量、补丁或验收状态。',
         {'summary': text, 'scope': text, 'findings': {'type': 'array', 'items': narrative_finding},
          'limitations': {'type': 'array', 'items': text}}, ['summary', 'scope', 'findings', 'limitations']),
    ]
    return {name: (description, properties, required) for name, description, properties, required in definitions}


async def run_audit(output_dir: Path, *, bundle: dict | None = None,
                    on_event: Callable[[dict], None] | None = None,
                    settings: ModelSettings | None = None, resume_from: Path | None = None,
                    review_feedback: list[dict] | None = None) -> dict:
    settings = settings or ModelSettings.from_env()
    if not settings.available:
        raise ValueError('实时模式需要配置模型端点、名称和密钥')
    from .autonomous import AutonomousWorkspace
    bundle = bundle or load_bundle(DEFAULT_BUNDLE)
    case = bundle['case']
    case_id = case['id']
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    # The HTTP host persists its new run state before invoking the agent.
    if any(path.name != 'state.json' or not path.is_file() or path.is_symlink()
           for path in output_dir.iterdir()):
        raise ValueError('输出目录必须为空；请为本次任务选择新目录，已有证据保持不变')
    engine = AutonomousWorkspace(case_id, output_dir, bundle=bundle)
    team = Collaboration(engine)
    events: list[dict] = []
    tools_called = 0
    agent_completed = False
    error = ''
    cancelled = interrupted = False
    budget_seconds = 1800 if engine.source_review else 600
    budget = asyncio.timeout(budget_seconds)
    prepared = finalized = False
    run_id = 'clauseguard-team-' + uuid4().hex
    tool_definitions = _tool_definitions()
    resume_prefix = False
    feedback_restart = None
    inherited_calls = 0
    titles = {'list_files': '浏览项目文件', 'read_file': '读取文件', 'read_baseline': '对照原始源码',
              'search_text': '搜索源码', 'write_file': '编写代码或测试', 'replace_text': '修改代码',
              'run_command': '运行实际测试 / 命令', 'record_finding': '记录条款与源码发现',
              'record_clause_assessment': '记录用户条款的源码证据与待补资料',
              'record_disposition': '记录问题处置', 'read_evidence': '读取交接证据', 'submit_review': '提交独立审查', 'submit_report': '整理报告说明'}

    def emit(phase, title, detail='', status='completed', preview=False, actor='host', **metadata):
        event = dict(time=utcnow(), phase=phase, title=title, detail=detail, status=status,
                     actor=actor, agent_label=ROLE_BY_ID[actor]['label'] if actor in ROLE_BY_ID else '宿主程序', **metadata)
        events.append(copy.deepcopy(event))
        outgoing = copy.deepcopy(event)
        if preview and prepared:
            snapshot = team.decorate(engine.build_report())
            outgoing['preview'] = snapshot
            checkpoint = {**snapshot, 'timeline': copy.deepcopy(events),
                'agent': {'mode': 'live', 'framework': 'openJiuwen Core', 'model': settings.model,
                          'completed': False, 'tools_called': tools_called,
                          'session_id': run_id, 'architecture': 'multi-agent', 'agents_count': len(ROLES)},
                'continuation': {'previous_run_id': resume_from.name if resume_from else None,
                                 'inherited_tools_called': inherited_calls,
                                 'review_feedback': copy.deepcopy(review_feedback or [])}}
            write_private(output_dir / 'checkpoint.json', checkpoint)
            engine.save_report(checkpoint)
        if on_event:
            on_event(outgoing)

    def record_cancellation():
        nonlocal cancelled, interrupted, error
        if interrupted:
            return
        engine.cancel()
        interrupted = True
        cancelled = not budget.expired()
        error = ('服务关闭或任务取消，本次协作运行已中断' if cancelled else
                 f'本次协作超过 {budget_seconds} 秒总预算，已停止执行并保留已有证据')
        emit('error', '任务已中断' if cancelled else '协作已超时', error, 'failed')

    def handoff(source, target, reason):
        record = {'from': source, 'to': target, 'reason': reason, 'time': utcnow()}
        team.state['handoffs'].append(record)
        emit('handoff', f"{ROLE_BY_ID.get(source, {'label': '宿主程序'})['label']} → {ROLE_BY_ID[target]['label']}",
             reason, preview=True, **{'from': source, 'to': target})

    async def verify():
        nonlocal finalized
        emit('acceptance', '宿主执行独立验收及完整回归', '对当前源码快照运行宿主持有用例与原有、新增测试', 'running')
        try:
            verification = await _blocking(engine.finalize)
        finally:
            # _blocking has joined the worker even on cancellation. Re-running
            # would erase its interrupted command or invalidate a prior review.
            finalized = True
        emit('acceptance', '独立验收已返回',
             f"{verification.get('checks_passed', 0)} / {verification.get('checks_total', 0)} 项通过",
             'completed' if verification.get('status') == 'passed' or (engine.source_review and verification.get('integrity_status')=='passed' and not verification.get('stale')) else 'failed', preview=True,
             verification_result=verification)
        regression = verification.get('final_regression', {})
        if pair := regression.get("paired"):
            emit("verification", "同一组新增测试已在两版运行",
                 f"原版通过 {pair['before_passed']}/{pair['total']}，修复版通过 {pair['after_passed']}/{pair['total']}；"
                 f"{pair['reproduced']} 项从失败变为通过。",
                 "completed" if pair["after_passed"] == pair["total"] else "failed")
        emit('verification', '最终完整回归已返回', regression.get('status', 'not_run'),
             'completed' if regression.get('status') == 'passed' or (not engine.execution_enabled and regression.get('status')=='not_run') else 'failed', preview=True, result=regression)

    async def run_stage(role: str, attempt: int = 1):
        nonlocal tools_called, resume_prefix
        prior = next((item for item in reversed(team.state['runs'])
                      if item['role'] == role and item['attempt'] == attempt), None)
        if feedback_restart == (role, attempt): resume_prefix = False
        if role == 'repairer' and any(not f['remediation'].get('disposition') for f in engine.build_report()['findings']):
            resume_prefix = False
        if resume_prefix and prior and prior['status'] == 'completed':
            if role != 'reviewer' or team.state['reviews'][-1]['decision'] != 'approve' or team.review_status(engine.build_report()) == 'approve':
                prior['reused_from'] = resume_from.name
                emit('agent_stage', ROLE_BY_ID[role]['label'] + '沿用已完成结果',
                     '源码、条款及保存工作区已匹配', preview=True, actor=role, agent_id=prior['id'])
                return
        resume_prefix = False
        from openjiuwen.core.foundation.llm import ModelClientConfig, ModelRequestConfig
        from openjiuwen.core.foundation.tool import LocalFunction, ToolCard
        from openjiuwen.core.single_agent import AgentCard, ReActAgentConfig, ReActAgent
        from openjiuwen.core.runner import Runner
        from openjiuwen.harness.rails.model_anomaly_detection_rail import ModelAnomalyDetectionRail

        identity = f'{run_id}-{role}-{attempt}'
        record = {'id': identity, 'role': role, 'attempt': attempt, 'status': 'running',
                  'started_at': utcnow(), 'ended_at': None, 'tools_called': 0, 'summary': ''}
        team.state['runs'].append(record)
        team.begin(role, attempt)
        registered = []
        cleanup_error = ''
        repeat_label = (' · 复修' if role == 'repairer' else ' · 复审') if attempt > 1 else ''
        emit('agent_stage', ROLE_BY_ID[role]['label'] + repeat_label + '开始',
             ROLE_BY_ID[role]['description'], 'running', preview=True, actor=role, agent_id=identity)

        def normalize_arguments(tool, arguments):
            if tool not in tool_definitions:
                return arguments
            properties, required = tool_definitions[tool][1:]
            optional = (set(properties) - set(required)) | {'reason'}
            return {key: value for key, value in arguments.items()
                    if key not in optional or (value is not None and not (value == '' and properties.get(key, {}).get('default') == '.'))}

        invocation = {}
        class InvocationTrace(ModelAnomalyDetectionRail):
            async def on_model_exception(self, ctx):
                if isinstance(ctx.exception, asyncio.CancelledError):
                    return
                before = self.transient_retry_count
                await super().on_model_exception(ctx)
                if self.transient_retry_count > before:
                    emit('agent_stage', '模型请求临时失败，重试当前请求',
                         settings.redact(str(ctx.exception))[:1500], 'running', preview=True,
                         actor=role, agent_id=identity, retry=self.transient_retry_count,
                         failure_stage='model')

            async def before_tool_call(self, ctx):
                invocation.clear()
                invocation.update(sdk_tool_call_id=getattr(ctx.inputs.tool_call, 'id', None), entered=False, recorded=False)
                arguments = ctx.inputs.tool_args
                error = ''
                if arguments is None or arguments == '':
                    arguments = {}
                elif isinstance(arguments, str):
                    try:
                        arguments = json.loads(arguments)
                    except ValueError:
                        error = '工具参数必须是有效 JSON 对象'
                if not isinstance(arguments, dict):
                    error = '工具参数必须是 JSON 对象'
                elif ctx.inputs.tool_name in tool_definitions:
                    unknown = set(arguments) - set(tool_definitions[ctx.inputs.tool_name][1]) - {'reason'}
                    if unknown:
                        error = '未知工具参数：' + ', '.join(sorted(unknown))
                if error:
                    ctx.exception = ValueError(error)
                    await self.on_tool_exception(ctx)
                    raise ctx.exception
                normalized = normalize_arguments(ctx.inputs.tool_name, arguments)
                ctx.inputs.tool_args = json.dumps(normalized, ensure_ascii=False)
                if normalized != arguments:
                    invocation['request_arguments'] = copy.deepcopy(arguments)

            async def on_tool_exception(self, ctx):
                nonlocal tools_called
                if invocation.get('entered') or invocation.get('recorded') or isinstance(ctx.exception, asyncio.CancelledError):
                    return
                invocation['recorded'] = True
                tools_called += 1
                record['tools_called'] += 1
                arguments = ctx.inputs.tool_args
                if isinstance(arguments, str):
                    try:
                        arguments = json.loads(arguments)
                    except ValueError:
                        arguments = {'raw_arguments': arguments}
                if not isinstance(arguments, dict):
                    arguments = {'raw_arguments': str(arguments)}
                result = {'error': settings.redact(str(ctx.exception)),
                          'failure_stage': 'arguments' if isinstance(ctx.exception, ValueError) else 'sdk'}
                name = str(ctx.inputs.tool_name or 'unknown')
                emit('tool_call', '工具请求校验失败 · ' + name, result['error'], 'failed',
                     preview=True, actor=role, agent_id=identity, tool=name,
                     call_id=f'tool-{tools_called:03d}', sdk_tool_call_id=invocation.get('sdk_tool_call_id'),
                     arguments=copy.deepcopy(arguments), result=result)

        observer = InvocationTrace(max_retries=0, transient_max_retries=1)
        observer_registered = False

        async def call(tool: str, arguments: dict):
            nonlocal tools_called
            invocation['entered'] = True
            tools_called += 1
            record['tools_called'] += 1
            arguments = normalize_arguments(tool, arguments)
            reason = str(arguments.pop('reason', ''))[:1000]
            call_id = f'tool-{tools_called:03d}'
            title = titles[tool]
            if arguments.get('path'):
                title += ' · ' + str(arguments['path'])
            metadata = dict(tool=tool, call_id=call_id, arguments=arguments, reason=reason,
                            actor=role, agent_id=identity, sdk_tool_call_id=invocation.get("sdk_tool_call_id"))
            if "request_arguments" in invocation:
                metadata["request_arguments"] = copy.deepcopy(invocation["request_arguments"])
            phase = {'write_file': 'repair', 'replace_text': 'repair', 'run_command': 'verification',
                     'record_finding': 'finding', 'submit_review': 'review', 'submit_report': 'report'}.get(tool, 'explore')
            emit(phase, title, reason, 'running', **metadata)
            try:
                if tools_called > 160:
                    raise RuntimeError("已达到本次协作任务的工具调用预算")
                result = await _blocking(team.invoke, role, tool, arguments)
            except asyncio.CancelledError:
                emit(phase, title, '任务已取消，工具工作线程已回收', 'failed', **metadata)
                raise
            except Exception as exc:
                result = {'error': settings.redact(f'{type(exc).__name__}: {exc}')}
                emit(phase, title, result['error'], 'failed', preview=True, result=result, **metadata)
                return result
            failed = isinstance(result, dict) and (bool(result.get('error')) or result.get('timed_out')
                     or ('returncode' in result and result['returncode'] != 0))
            detail = f"退出码 {result['returncode']}" if isinstance(result, dict) and 'returncode' in result else '已取得真实工具结果'
            changed = tool not in {'list_files', 'read_file', 'read_baseline', 'search_text', 'read_evidence'}
            emit(phase, title, detail, 'failed' if failed else 'completed', preview=changed or failed, result=result, **metadata)
            if tool in {'read_file', 'read_baseline'} and 'content' in result:
                # The model needs one numbered copy; the saved trace retains structured lines.
                return {key: value for key, value in result.items() if key != 'lines'}
            return result

        def wrap(name):
            async def invoke(**kwargs):
                return await call(name, kwargs)
            return invoke

        try:
            agent = ReActAgent(card=AgentCard(id=identity, description=ROLE_BY_ID[role]['description'])).configure(
                ReActAgentConfig(
                    model_client_config=ModelClientConfig(client_provider='OpenAI', api_base=settings.api_base,
                        api_key=settings.api_key, api_mode=settings.api_mode, custom_headers=settings.headers or None,
                        timeout=settings.timeout, verify_ssl=True),
                    model_config_obj=ModelRequestConfig(model=settings.model),
                    max_iterations=(48 if engine.source_review and role != 'reporter' else
                                    {'inspector': 24, 'repairer': 24, 'reviewer': 24, 'reporter': 14}[role]),
                    parallel_tool_calls=False,
                    prompt_template=[{'role': 'system', 'content': COMMON_PROMPT + PROMPTS[role]}]))
            await agent.register_rail(observer)
            observer_registered = True
            for name in ROLE_BY_ID[role]['permissions']:
                if name == 'run_command' and not engine.execution_enabled:continue
                if name in {'write_file', 'replace_text'} and engine.source_review and not engine._findings:continue
                description, properties, required = tool_definitions[name]
                properties={**properties}
                if name=='read_evidence':properties['section']={**properties['section'],'enum':sorted(EVIDENCE_SECTIONS[role])}
                schema = {'type': 'object', 'properties': {**properties,
                          'reason': {'type': 'string', 'description': '一句话说明此次操作的目的（可选）'}},
                          'required': required, 'additionalProperties': False}
                tool = LocalFunction(ToolCard(id=f'{identity}-{name}', name=name, description=description,
                                              input_params=schema), wrap(name))
                Runner.resource_mgr.add_tool(tool)
                registered.append(tool.card.id)
                agent.ability_manager.add(tool.card)
            query = case['task'] + '\n你当前的角色是' + ROLE_BY_ID[role]['label'] + '。'
            if resume_from is not None and role == 'inspector':
                query += '这是同一确认快照的继续审查。先通过 read_evidence(section=audit) 查看已保存的发现和条款意见，补齐未完成条款，不重复记录发现；仍须亲自读取所引用实现。'
            if review_feedback:
                query += '\n本次人工复核要求（按源码证据核实，保持工具权限和原测试保护）：' + json.dumps(review_feedback, ensure_ascii=False)
            if attempt > 1:
                query += '这是第 2 轮，请读取审查 Agent 的最新具体意见与当前证据。'
            pending = [item for item in engine.standard.get("review_requirements", [])
                       if item["id"] not in engine._clause_assessments] if role == "inspector" and engine.source_review else []
            answers = []
            for requirement in pending or [None]:
                current = query
                if requirement is not None:
                    current += "\n本次仅审查 " + requirement["id"] + "（" + requirement["title"] + "）。保存本条意见及真实发现后结束本次调用；不要处理其他条款。"
                    emit("agent_stage", "检查条款 · " + requirement["id"], requirement["title"],
                         "running", actor=role, agent_id=identity, preview=True)
                result = await Runner.run_agent(agent=agent, inputs={"query": current, "conversation_id": identity})
                if not isinstance(result, dict) or result.get("result_type") != "answer":
                    raise RuntimeError("该 Agent 未正常结束；已保留实际工具轨迹")
                if requirement is not None and requirement["id"] not in engine._clause_assessments:
                    raise RuntimeError("检查 Agent 未保存条款意见：" + requirement["id"])
                answers.append(str(result.get("output", "")))
            result = {**result, "output": "\n".join(answers)}
            required_sources={'standard.json',*bundle['verification']['targets']}
            if engine.source_review:
                required_sources.update(f['file'] for f in engine._findings)
                required_sources.update(s['file'] for a in engine._clause_assessments.values() for s in a['sources'])
            if role=='inspector' and required_sources-team.reads:
                missing=sorted(required_sources-team.reads)
                record['completion_repair']={'initial_answer':str(result.get('output',''))[:16000],'missing_sources':missing}
                emit('agent_stage','检查 Agent 补齐未读分页','、'.join(missing),'running',actor=role,agent_id=identity)
                result=await Runner.run_agent(agent=agent,inputs={'query':'宿主完成校验发现仍未完整读取以下文件：'+', '.join(missing)+'. 请继续同一任务，按 read_file 返回的 next_unread_offset 和 next_unread_column 补齐遗漏内容，直到 file_complete=true。已有发现和条款意见已经保存，不要重复记录；补齐后再结束。','conversation_id':identity})
                if not isinstance(result,dict) or result.get('result_type')!='answer':raise RuntimeError('检查 Agent 补读未正常结束')
            if role == 'inspector' and bundle['verification']['profile']=='web-accessibility' and 'browser' not in team.evidence_reads:
                raise RuntimeError('检查 Agent 未完整读取分页的实际浏览器失败与待复核证据')
            if role == 'inspector' and not ({r['id'] for r in engine.standard.get('review_requirements',[])} <= set(engine._clause_assessments)):
                raise RuntimeError('检查 Agent 未逐项记录用户条款的证据与待补资料')
            if role == 'inspector' and (not required_sources <= team.reads or not any(p in engine._baseline for p in team.reads)):
                raise RuntimeError('检查 Agent 缺少实际读取标准和项目实现的证据')
            if role == 'repairer':
                ran = any(e.get('agent_id') == identity and e.get('tool') == 'run_command'
                          and isinstance(e.get('result'), dict) and 'returncode' in e['result'] for e in events)
                missing_dispositions = [f['id'] for f in engine.build_report()['findings'] if not (f['remediation'].get('disposition') or {}).get('current')]
                if 'audit' not in team.evidence_reads or (engine.execution_enabled and not ran) or missing_dispositions:
                    record['completion_repair']={'initial_answer':str(result.get('output',''))[:16000],'missing_audit':'audit' not in team.evidence_reads,'missing_command':not ran}
                    emit('agent_stage','修复 Agent 补齐交接与执行证据','继续读取未完成交接或运行真实项目测试','running',actor=role,agent_id=identity)
                    result=await Runner.run_agent(agent=agent,inputs={'query':'宿主完成校验尚未通过。请以 read_evidence(section=audit,offset=0,limit=1) 分页读完检查交接，直到 next_offset=null；已有修改和命令保留，不要重做。只有配置了 project_test 或采用自动检查模式，才补齐真实测试；纯静态模式不执行。对每个 finding_id 使用 record_disposition 登记最新处置状态、summary 和 changed_files，所有后续修改完成后再登记。随后再结束本角色。','conversation_id':identity})
                    ran=any(e.get('agent_id')==identity and e.get('tool')=='run_command' and isinstance(e.get('result'),dict) and 'returncode' in e['result'] for e in events)
                if any(not (f['remediation'].get('disposition') or {}).get('current') for f in engine.build_report()['findings']):
                    raise RuntimeError('修复 Agent 未完成逐项处置或处置关联的文件版本已变化')
                if 'audit' not in team.evidence_reads or (engine.execution_enabled and not ran):
                    raise RuntimeError('修复 Agent 缺少交接读取或实际命令证据')
            if role == 'reviewer' and not team.submitted_review:
                raise RuntimeError('审查 Agent 未提交通过引用校验的独立审查意见')
            if role == 'reporter' and not team.submitted_report:
                raise RuntimeError('报告 Agent 未提交通过引用校验的报告说明')
            record['summary'] = str(result.get('output', ''))[:16000]
            record['status'] = 'completed'
            record['files_read']=sorted(team.reads)
            if role=='inspector':engine._inspected_paths={p for p in team.reads if p in engine._baseline}
        except asyncio.CancelledError:
            record_cancellation()
            record.update(status='failed', error=error)
            raise
        except Exception as exc:
            record.update(status='failed', error=settings.redact(f'{type(exc).__name__}: {exc}'))
            raise
        finally:
            try:
                try:
                    if observer_registered:
                        await agent.unregister_rail(observer)
                except asyncio.CancelledError:
                    record_cancellation()
                    record.update(status='failed', error=error)
                    raise
                except Exception as exc:
                    cleanup_error = settings.redact(f'调用观察器释放失败: {exc}')
                finally:
                    for tool_id in registered:
                        try:
                            Runner.resource_mgr.remove_tool(tool_id)
                        except Exception as exc:
                            cleanup_error = cleanup_error or settings.redact(f'工具释放失败: {exc}')
                    try:
                        await Runner.release(identity, force=True)
                    except asyncio.CancelledError:
                        record_cancellation()
                        record.update(status='failed', error=error)
                        raise
                    except Exception as exc:
                        cleanup_error = cleanup_error or settings.redact(f'会话释放失败: {exc}')
                    if cleanup_error:
                        record.update(status='failed', error=cleanup_error)
            finally:
                record['ended_at'] = utcnow()
                team.active_role = None
                emit('agent_stage', ROLE_BY_ID[role]['label'] + ('完成' if record['status'] == 'completed' else '未完成'),
                     record.get('error') or record['summary'], record['status'], preview=not cancelled,
                     actor=role, agent_id=identity)
            if cleanup_error:
                raise RuntimeError(cleanup_error)

    try:
        emit('start', '多智能体协作已启动', 'openJiuwen · 4 个独立 Agent · ' + case['name'])
        emit('sandbox', '检查本机执行边界', '准备源码副本并运行修复前独立验收', 'running')
        preparation = await _blocking(engine.prepare)
        prepared = True
        if resume_from is not None:
            checkpoint = resume_from / 'checkpoint.json'
            previous = json.loads((checkpoint if checkpoint.exists() else resume_from / 'report.json').read_text())
            await _blocking(engine.restore, resume_from, previous)
            team.state = copy.deepcopy(previous['collaboration'])
            events[:0] = [{**copy.deepcopy(event), 'origin_run_id': resume_from.name}
                          for event in previous.get('timeline', [])]
            inherited_calls = previous['agent'].get('tools_called', 0) + previous.get('continuation', {}).get('inherited_tools_called', 0)
            finalized = not engine.build_report()['verification']['stale']
            resume_prefix = True
            prior_feedback = previous.get('continuation', {}).get('review_feedback', [])
            if review_feedback and {r['requirement_id']: r['reason'] for r in review_feedback} != {r['requirement_id']: r['reason'] for r in prior_feedback}:
                repair = next((r for r in reversed(team.state['runs']) if r['role'] == 'repairer'), None)
                feedback_restart = ('repairer', repair['attempt']) if engine._findings and repair else ('inspector', 1)
        emit('sandbox', '工作区与沙盒已就绪', '开始检查 → 修复 → 独立审查 → 报告', preview=True, result=preparation)
        from openjiuwen.core.common.logging.log_config import configure_log_config
        configure_log_config({'level': 'ERROR', 'output': [], 'interface_output': [], 'performance_output': []})
        async with budget:
            await run_stage('inspector')
            handoff('inspector', 'repairer', '交付已记录的问题和条款引用；修复 Agent 自行生成补丁与测试。')
            await run_stage('repairer')
            if not finalized or engine.build_report()['verification']['stale']:
                await verify()
            handoff('host', 'reviewer', '源码修改已停止，交付原始源码、实际 diff、自测和宿主独立验证结果。')
            await run_stage('reviewer')
            first_review = next(r for r in reversed(team.state['reviews']) if r['attempt'] == 1)
            if first_review['decision'] == 'request_changes':
                handoff('reviewer', 'repairer', '审查打回：按具体意见复修，最多一次；旧版批准不沿用。')
                await run_stage('repairer', 2)
                if not finalized or engine.build_report()['verification']['stale']:
                    await verify()
                handoff('host', 'reviewer', '复修后已重新运行宿主验收，请对当前版本独立复审。')
                await run_stage('reviewer', 2)
            handoff('reviewer', 'reporter', '交付最终审查决定与真实验证证据，保留未解决问题和失败。')
            await run_stage('reporter')
            agent_completed = True
    except asyncio.CancelledError:
        record_cancellation()
    except Exception as exc:
        if budget.expired():
            record_cancellation()
        else:
            error = settings.redact(f'{type(exc).__name__}: {exc}')
            emit('error', '多智能体协作未完成', error, 'failed')
    finally:
        # Interrupted work still gets host-held checks and durable partial artifacts.
        if prepared and not finalized:
            try:
                await verify()
            except asyncio.CancelledError:
                record_cancellation()
            except Exception as exc:
                error = error or settings.redact(f'独立验收未完成: {type(exc).__name__}: {exc}')
                emit('acceptance', '独立验收失败', error, 'failed')

    try:
        report = team.decorate(engine.build_report())
    except Exception:
        report = {'schema_version': '2.0', 'case_id': case_id, 'title': 'ClauseGuard 协作审查报告',
                  'generated_at': utcnow(), 'repository': {'name': case['name']},
                  'standard': {}, 'scope': {'description': '本次执行边界未能准备完成'},
                  'summary': {'findings': 0, 'patched': 0, 'verified': 0, 'manual_review': 0},
                  'findings': [], 'verification': {'status': 'not_run', 'checks_total': 0, 'checks_passed': 0},
                  'changes': [], 'commands': [], 'artifacts': {}, 'limitations': [],
                  'collaboration': copy.deepcopy(team.state)}
    if not agent_completed or error:
        report['outcome'] = 'failed'
    if error:
        report['error'] = error
    narrative = team.state.get('narrative') or {}
    report['agent'] = {'mode': 'live', 'framework': 'openJiuwen Core', 'framework_version': version('openjiuwen'),
                       'model': settings.model, 'summary': narrative.get('summary', ''), 'tools_called': tools_called,
                       'completed': agent_completed, 'session_id': run_id, 'architecture': 'multi-agent',
                       'agents_count': len(ROLES)}
    report['title'] = '多智能体代码合规审查与修复报告'
    emit('report', '已保存协作证据报告', '包含各 Agent 的权限、交接、独立审查和实际验证结果',
         'failed' if report.get('outcome') == 'failed' else 'completed')
    if resume_from is not None:
        report['continuation'] = {'previous_run_id': resume_from.name, 'new_tools_called': tools_called,
                                  'inherited_tools_called': inherited_calls,
                                  'reused_stages': [r['id'] for r in team.state['runs'] if r.get('reused_from')],
                                  'review_feedback': copy.deepcopy(review_feedback or [])}
    report['timeline'] = events
    write_report(report, output_dir)
    if cancelled:
        raise asyncio.CancelledError
    return report
