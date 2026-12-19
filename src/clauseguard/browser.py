"""Versioned axe rules and browser-backed host acceptance."""
from __future__ import annotations
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from .config import PACKAGE_ROOT
from .sandbox import SANDBOX_EXEC,SandboxError,_literal,_stop_group

VENDOR=PACKAGE_ROOT/'web/vendor/axe'
EDGE=Path('/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge')
COMMON_RULES=['label','image-alt','document-title','html-has-lang','html-lang-valid','button-name','link-name','select-name','aria-valid-attr-value','aria-allowed-attr','aria-required-attr','duplicate-id-aria']

def catalog():
    data=json.loads((VENDOR/'rules.json').read_text())
    return {'version':data['version'],'rules':[{'id':r['ruleId'],'title':r['help'],'text':r['description'],'source_url':r['helpUrl'],
        'wcag_tags':[tag for tag in r['tags'] if tag.startswith('wcag')]} for r in data['rules']]}

def standard_for(rule_ids=None):
    data=catalog();known={r['id']:r for r in data['rules']}
    ids=rule_ids if rule_ids is not None else [r for r in COMMON_RULES if r in known]
    if not isinstance(ids,list) or not ids or len(ids)>68 or len(set(ids))!=len(ids) or any(not isinstance(r,str) or r not in known for r in ids):
        raise ValueError('请选择已登记且不重复的浏览器规则')
    return {'name':'WCAG 2.1 自动检查（axe-core）','version':data['version'],'license':'MPL-2.0 / W3C document license',
        'source_url':'https://www.w3.org/TR/WCAG21/','requirements':[known[r] for r in ids]}

def browser_status():
    available=sys.platform=='darwin' and SANDBOX_EXEC.is_file() and EDGE.is_file()
    return {'available':available,'browser':'Microsoft Edge','engine':'axe-core 4.11.0',
        'reason':'' if available else '浏览器验收需要本机 Microsoft Edge 与 macOS Seatbelt'}

class BrowserAcceptance:
    def __init__(self):
        self._cancelled=threading.Event();self._process=None
    def cancel(self):
        self._cancelled.set()
        if self._process is not None:_stop_group(self._process)
    def inspect(self,root:Path,pages:list[str],rule_ids:list[str]):
        if not browser_status()['available']:raise SandboxError(browser_status()['reason'])
        if self._cancelled.is_set():raise SandboxError('Browser acceptance cancelled')
        if not 1<=len(pages)<=16:raise ValueError('浏览器验收每个快照支持 1 至 16 个 HTML 入口')
        root=root.resolve();started=time.monotonic()
        python=Path(sys._base_executable).resolve();runtime=Path(sys.base_prefix).resolve()
        with tempfile.TemporaryDirectory(prefix='cg-',dir='/tmp') as temporary:
            state=Path(temporary).resolve();profile=state/'seatbelt.sb';wrapper=state/'edge'
            system=[Path('/System'),Path('/Library/Fonts'),Path('/Library/Apple/System'),Path('/private/preboot'),Path('/private/var/db/dyld'),Path('/private/var/db/ignition'),Path('/private/var/db/timezone'),Path('/usr/lib'),Path('/usr/share'),Path('/dev'),EDGE.parent.parent.parent,runtime,root,state]
            lines=['(version 1)','(allow default)','(deny file-read*)','(deny file-write*)','(deny network*)','(deny process-exec)',
                f'(allow process-exec (subpath {_literal(EDGE.parent.parent)}))',f'(allow process-exec (literal {_literal(python)}))','(allow file-read-metadata)','(allow file-read* (literal "/"))',
                *[f'(allow file-read* (subpath {_literal(path)}))' for path in system],
                f'(allow file-write* (subpath {_literal(state)}))',
                f'(allow network* (local unix-socket (subpath {_literal(state)})))',
                f'(allow network-outbound (remote unix-socket (subpath {_literal(state)})))',
                '(allow file-write* (literal "/dev/null"))']
            # The disposable Edge home has no login keychain. Don't prompt the desktop to create one.
            lines.append('(deny mach-lookup (global-name "com.apple.authd"))')
            profile.write_text('\n'.join(lines))
            wrapper.write_text('#!/bin/sh\nexec /usr/bin/sandbox-exec -f "$CG_PROFILE" "$CG_EDGE" "$@"\n');wrapper.chmod(0o700)
            marker='CG-BROWSER-'+secrets.token_hex(16)+':'
            environment={'PATH':'/usr/bin:/bin','HOME':str(state),'TMPDIR':str(state),'LANG':'en_US.UTF-8','LC_ALL':'en_US.UTF-8',
                'OPENSSL_CONF':'/dev/null','CG_PROFILE':str(profile),'CG_EDGE':str(EDGE),'CFFIXED_USER_HOME':str(state),'MAC_CHROMIUM_TMPDIR':str(state)}
            import socket
            sentinel=state.parent/('cg-private-'+secrets.token_hex(10));sentinel.write_text('private browser probe')
            try:
                with socket.socket() as listener:
                    listener.bind(('127.0.0.1',0));listener.listen(1)
                    code='\n'.join(['import os,socket',f'path={str(sentinel)!r}',
                        'try: open(path).read()',"except PermissionError: pass","else: raise AssertionError('outside read escaped')",
                        "try: open(path,'w').write('changed')",'except PermissionError: pass',"else: raise AssertionError('outside write escaped')",
                        f'address={listener.getsockname()!r}','sock=socket.socket()',
                        'try: sock.connect(address)','except PermissionError: pass',"else: raise AssertionError('IP network escaped')",
                        "assert not any(k.startswith(('LLM_', 'OPENAI_', 'ZAI_')) for k in os.environ)","print('browser-boundary-ok')"])
                    probe=subprocess.run([str(SANDBOX_EXEC),'-f',str(profile),str(python),'-I','-S','-c',code],capture_output=True,env=environment,cwd=state,timeout=8)
                    if probe.returncode or probe.stdout.strip()!=b'browser-boundary-ok' or sentinel.read_text()!='private browser probe':
                        raise SandboxError('浏览器系统隔离验证失败：'+probe.stderr.decode(errors='replace')[:1000])
            finally:sentinel.unlink(missing_ok=True)
            config={'root':str(root),'pages':pages,'rules':rule_ids,'vendor':str(VENDOR),'wrapper':str(wrapper),'profile_dir':str(state/'profile'),'environment':environment,'marker':marker}
            proc=subprocess.Popen([sys.executable,'-I',str(PACKAGE_ROOT/'browser_worker.py')],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=environment,start_new_session=True)
            self._process=proc
            try:
                if self._cancelled.is_set():_stop_group(proc)
                stdout,stderr=proc.communicate(json.dumps(config).encode(),timeout=90)
            except subprocess.TimeoutExpired:
                _stop_group(proc);stdout,stderr=proc.communicate();raise SandboxError('浏览器验收超时，进程已回收')
            finally:self._process=None
            if self._cancelled.is_set():raise SandboxError('Browser acceptance cancelled')
            if proc.returncode or len(stdout)>512*1024 or marker.encode() not in stdout:
                raise SandboxError('浏览器验收未完成：'+stderr.decode(errors='replace')[:7000])
            result=json.loads(stdout.rsplit(marker.encode(),1)[1]);result['duration_s']=round(time.monotonic()-started,3)
            result['sandbox']={'backend':'macos-seatbelt','network':'denied','page_code':'isolated browser process','credentials':'not inherited','profile':'disposable','verified':['outside_read_denied','outside_write_denied','ip_network_denied','no_credentials']}
            return result
