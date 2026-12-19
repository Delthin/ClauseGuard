"""Shared static-form fixtures and an explicitly synthetic SDK; no model calls."""
import sys
import json
from types import ModuleType, SimpleNamespace
from clauseguard.collaboration import ROLE_BY_ID
from clauseguard.config import ModelSettings
from clauseguard.inputs import DEFAULT_BUNDLE, load_bundle

PAGE = 'accessibility/html/bad-form.html'
SETTINGS = ModelSettings(model='synthetic-no-network', api_base='https://invalid.local', api_key='synthetic-key')

def labelled(text):
    return (text.replace('<p>Enter your name:</p>', '<label for="name">Enter your name:</label>')
            .replace('name="name"', 'name="name" id="name"')
            .replace('<p>Enter your age:</p>', '<label for="age">Enter your age:</label>')
            .replace('name="age"', 'name="age" id="age"'))

TEST_SOURCE = chr(10).join(['import unittest', 'from pathlib import Path', 'class Labels(unittest.TestCase):',
    '    def test_labels(self):', '        self.assertIn("<label", Path("' + PAGE + '").read_text())'])

def finding():
    return {'requirement_id': '1.3.1', 'title': 'Synthetic form caption observation', 'severity': 'medium',
            'file': PAGE, 'line_start': 12, 'line_end': 17, 'explanation': 'Visible captions are not associated.',
            'remediation': 'Associate captions while preserving the controls.'}

def patch(workspace):
    workspace.write_file(PAGE, labelled(workspace._baseline[PAGE].decode()))
    workspace.write_file('test_labels.py', TEST_SOURCE)
    return workspace.finalize()

def read_review(team):
    for section in ('audit', 'changes', 'verification', 'commands'):
        offset = 0
        while True:
            result = team.invoke('reviewer', 'read_evidence', {'section': section, 'offset': offset, 'limit': 4})
            if not result.get('next_offset'): break
            offset = result['next_offset']
    report = team.workspace.build_report()
    for path in ['standard.json', PAGE, *[c['file'] for c in report['changes'] if c['after_sha256']]]:
        offset = 1
        while True:
            result = team.invoke('reviewer', 'read_file', {'path': path, 'offset': offset, 'limit': 160})
            if offset + len(result['lines']) > result['total_lines']: break
            offset += len(result['lines'])
    team.invoke('reviewer', 'read_baseline', {'path': PAGE})

def install_sdk(monkeypatch, script, release=None, native_tools=False, source_review=False):
    from openjiuwen.core.single_agent.rail import AgentRail
    from openjiuwen.core.foundation.tool import LocalFunction as NativeFunction, ToolCard as NativeCard
    from openjiuwen.core.runner import Runner as NativeRunner
    from openjiuwen.core.common.logging.log_config import configure_log_config as configure_native_log
    from openjiuwen.core.single_agent import ReActAgent as NativeAgent, AgentCard as NativeAgentCard
    from openjiuwen.core.foundation.llm import ToolCall
    from openjiuwen.core.single_agent.rail import AgentCallbackContext
    modules = {}
    for path in ('openjiuwen', 'openjiuwen.core', 'openjiuwen.core.foundation', 'openjiuwen.core.foundation.llm',
                 'openjiuwen.core.foundation.tool', 'openjiuwen.core.single_agent', 'openjiuwen.core.single_agent.rail', 'openjiuwen.core.runner',
                 'openjiuwen.core.common', 'openjiuwen.core.common.logging', 'openjiuwen.core.common.logging.log_config'):
        original = sys.modules.get(path)
        module = ModuleType(path)
        if original is not None: module.__dict__.update(original.__dict__)
        else: module.__path__ = []
        modules[path] = module
        monkeypatch.setitem(sys.modules, path, module)
    class Value:
        def __init__(self, **kwargs): self.__dict__.update(kwargs)
    class LocalFunction:
        def __init__(self, card, func): self.card, self.invoke = card, func
    class Agent:
        def __init__(self, card):
            self.card = card; self.rails = []; self.ability_manager = SimpleNamespace(add=lambda cards: None)
        def configure(self, config): self.config = config; return self
        async def register_rail(self, rail): self.rails.append(rail)
        async def unregister_rail(self, rail): self.rails.remove(rail)
    class Resources:
        def __init__(self): self.tools = {}
        def add_tool(self, tool): self.tools[tool.card.id] = tool
        def remove_tool(self, identity): self.tools.pop(identity)
        def get_tool(self, tool_id, tag=None, session=None): return self.tools[tool_id]
    class Runner:
        resource_mgr = Resources()
        @staticmethod
        async def run_agent(agent, inputs):
            role, attempt = agent.card.id.rsplit('-', 2)[-2:]
            native = NativeAgent(NativeAgentCard(id=agent.card.id)) if native_tools else None
            if native:
                native.ability_manager.add([t.card for t in Runner.resource_mgr.tools.values()])
                for rail in agent.rails: await native.register_rail(rail)
            sequence = 0
            def wrap(tool):
                async def invoke(**kwargs):
                    nonlocal sequence
                    sequence += 1
                    if native:
                        request = ToolCall(id=f'native-call-{sequence}', type='function', name=tool.card.name, arguments=json.dumps(kwargs))
                        results = await native.ability_manager.execute(AgentCallbackContext(agent=native), request,
                            None, parallel_tool_calls=False)
                        assert isinstance(request.arguments, str), 'SDK tool history must retain JSON strings for the next model request'
                        result, message = results[0]
                        return result if result is not None else {'error':message.content}
                    ctx = SimpleNamespace(inputs=SimpleNamespace(tool_call=SimpleNamespace(id=f'synthetic-call-{sequence}'),
                        tool_name=tool.card.name, tool_args=kwargs), exception=None)
                    try:
                        for rail in agent.rails: await rail.before_tool_call(ctx)
                        return await tool.invoke(**json.loads(ctx.inputs.tool_args))
                    except Exception as exc:
                        ctx.exception = exc
                        for rail in agent.rails: await rail.on_tool_exception(ctx)
                        return {'error': str(exc)}
                return invoke
            tools = {t.card.name: wrap(t) for t in Runner.resource_mgr.tools.values()}
            expected = set(ROLE_BY_ID[role]['permissions'])
            if source_review: expected.discard('run_command')
            assert set(tools) == expected
            try:
                await script(role, int(attempt), tools)
            finally:
                if native:
                    for rail in agent.rails: await native.unregister_rail(rail)
            return {'result_type': 'answer', 'output': 'synthetic fixture only'}
        @staticmethod
        async def release(identity, force=True):
            if release: await release(identity)
    llm = modules['openjiuwen.core.foundation.llm']; llm.ModelClientConfig = Value; llm.ModelRequestConfig = Value
    tool = modules['openjiuwen.core.foundation.tool']; tool.ToolCard = NativeCard if native_tools else Value; tool.LocalFunction = NativeFunction if native_tools else LocalFunction
    modules['openjiuwen.core.single_agent.rail'].AgentRail = AgentRail
    Runner.callback_framework = NativeRunner.callback_framework
    single = modules['openjiuwen.core.single_agent']; single.AgentCard = Value; single.ReActAgentConfig = Value; single.ReActAgent = Agent
    modules['openjiuwen.core.runner'].Runner = Runner
    modules['openjiuwen.core.common.logging.log_config'].configure_log_config = configure_native_log if native_tools else lambda config: None
    return Runner

def complete_script(retry=False, fail_reporter=False, assert_nulls=False):
    state = SimpleNamespace(calls=[])
    async def script(role, attempt, tools):
        state.calls.append((role, attempt))
        if role == 'inspector':
            if assert_nulls:
                assert 'error' not in await tools['list_files'](path=None)
                assert 'error' not in await tools['list_files'](path='')
                assert 'error' in await tools['read_file'](path=None)
                assert 'error' in await tools['read_file'](path='')
            standard = await tools['read_file'](path='standard.json', offset=None, limit=None)
            assert 'error' not in standard and standard['content'] and 'lines' not in standard
            await tools['read_file'](path=PAGE)
            await tools['record_finding'](finding=finding())
        elif role == 'repairer':
            await tools['read_evidence'](section='audit', offset=None, limit=None)
            before = await tools['read_file'](path=PAGE)
            if attempt == 1:
                await tools['write_file'](path=PAGE, content=labelled((load_bundle(DEFAULT_BUNDLE)['root'] / PAGE).read_text()))
                await tools['write_file'](path='test_labels.py', content=TEST_SOURCE)
            else: await tools['read_evidence'](section='review')
            await tools['run_command'](arguments=['-m', 'unittest', 'discover', '-v'])
            assert 'error' not in await tools['record_disposition'](finding_id='CG-001', status='addressed', summary='Label association and regression coverage.', changed_files=[PAGE, 'test_labels.py'])
        elif role == 'reviewer':
            for section in ('audit', 'changes', 'verification', 'commands'): await tools['read_evidence'](section=section)
            for path in ('standard.json', PAGE, 'test_labels.py'): await tools['read_file'](path=path)
            await tools['read_baseline'](path=PAGE)
            decision = 'request_changes' if retry and attempt == 1 else 'approve'
            result = await tools['submit_review'](decision=decision, summary='Synthetic independent review.',
                issues=[{'finding_id': 'CG-001', 'detail': 'Synthetic requested follow-up.'}] if decision != 'approve' else [])
            assert 'error' not in result, result
        else:
            if fail_reporter: raise RuntimeError('Synthetic reporter interruption')
            for section in ('audit', 'verification', 'review'): await tools['read_evidence'](section=section)
            result = await tools['submit_report'](summary='Synthetic report.', scope='Selected static form only.',
                findings=[{'finding_id': 'CG-001', 'explanation': 'Caption association and host checks observed.', 'command_ids': []}],
                limitations=['Synthetic SDK; no real model call.'])
            assert 'error' not in result, result
    return state, script
