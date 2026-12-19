"""Trusted driver for page code executed by an OS-isolated Edge process."""
import json
import mimetypes
from pathlib import Path
import sys
from urllib.parse import unquote,urlsplit
from playwright.sync_api import sync_playwright

def serve(route,root,missing,loaded):
    request=route.request;url=urlsplit(request.url)
    if url.scheme!='http' or url.hostname!='clauseguard.invalid' or request.method!='GET':
        missing.append({'path':request.url,'type':request.resource_type,'reason':'network blocked'});route.abort('blockedbyclient');return
    parts=Path(unquote(url.path).lstrip('/'))
    if parts.is_absolute() or '..' in parts.parts or any(p.startswith('.') for p in parts.parts):route.abort('blockedbyclient');return
    target=root/parts
    if any(p.is_symlink() for p in [target,*target.parents]) or not target.is_file() or target.stat().st_nlink!=1 or target.stat().st_size>1024*1024:
        missing.append({'path':url.path,'type':request.resource_type,'reason':'not in snapshot'});route.fulfill(status=404,body='Not in confirmed input snapshot');return
    loaded.add(parts.as_posix())
    route.fulfill(status=200,body=target.read_bytes(),content_type=mimetypes.guess_type(str(target))[0] or 'application/octet-stream')

def run(config):
    root=Path(config['root']).resolve();vendor=Path(config['vendor']);checks=[];pages=[]
    with sync_playwright() as p:
        context=p.chromium.launch_persistent_context(config['profile_dir'],executable_path=config['wrapper'],headless=True,
            viewport={'width':1440,'height':1000},service_workers='block',
            args=['--no-first-run','--disable-sync','--disable-background-networking','--password-store=basic','--use-mock-keychain'],env=config['environment'])
        missing=[];loaded=set()
        context.route('**/*',lambda route:serve(route,root,missing,loaded))
        try:
            for filename in config['pages']:
                page=context.new_page();errors=[];missing.clear();loaded.clear()
                page.on('pageerror',lambda error:errors.append(str(error)[:1000]))
                try:
                    page.goto('http://clauseguard.invalid/'+filename,wait_until='networkidle',timeout=15000)
                    page.add_script_tag(content=(vendor/'axe.min.js').read_text())
                    page.evaluate('locale=>axe.configure({locale})',json.loads((vendor/'zh_CN.json').read_text()))
                    result=page.evaluate('async rules=>await axe.run(document,{runOnly:{type:"rule",values:rules},resultTypes:["violations","passes","incomplete","inapplicable"]})',config['rules'])
                    found={}
                    for kind,status in [('passes','pass'),('incomplete','needs_review'),('violations','fail')]:
                        for item in result[kind]:
                            nodes=[{'target':node['target'],'html':node['html'][:1500],'message':node.get('failureSummary','')[:2000]} for node in (item['nodes'] if status != 'pass' else [])]
                            found[item['id']]={'name':filename+':'+item['id'],'file':filename,'rule_id':item['id'],'kind':'accessibility','status':status,
                                'details':item['help'],'source_url':item['helpUrl'],'wcag_tags':[t for t in item['tags'] if t.startswith('wcag')],'nodes':nodes,'node_count':len(item['nodes'])}
                    checks.extend(found.values())
                    signature=page.evaluate('''() => ({text:document.body.innerText, nodes:Array.from(document.querySelectorAll('form,input,select,textarea,button,a,img,link[rel=stylesheet],script[src]')).map(node=>({tag:node.tagName,attrs:Object.fromEntries(Array.from(node.attributes).filter(a=>['action','method','enctype','target','name','type','value','required','disabled','readonly','multiple','min','max','step','minlength','maxlength','pattern','autocomplete','href','src','srcset','rel'].includes(a.name)).map(a=>[a.name,a.value])),value:['INPUT','TEXTAREA','SELECT'].includes(node.tagName)?node.value:null}))})''')
                    pages.append({'signature':signature,'file':filename,'title':page.title(),'axe_version':result['testEngine']['version'],'inapplicable':[v['id'] for v in result['inapplicable']],'script_errors':errors,'missing_resources':list(missing),'loaded_resources':sorted(loaded)})
                    if any(item['type'] in {'script','stylesheet','font','fetch','xhr','document'} for item in missing):
                        checks.append({'name':filename+':resources','file':filename,'kind':'regression','status':'needs_review','details':'页面依赖或运行数据未完整接入','resources':list(missing)})
                    if errors:checks.append({'name':filename+':rendering','file':filename,'kind':'regression','status':'needs_review','details':'页面脚本执行存在错误','errors':errors})
                except Exception as error:
                    checks.append({'name':filename+':browser','file':filename,'kind':'accessibility','status':'error','details':str(error)[:2000]})
                finally:page.close()
        finally:context.close()
    return {'checks':checks,'pages':pages,'engine':'axe-core','engine_version':'4.11.0','browser':'Microsoft Edge','viewport':{'width':1440,'height':1000}}

if __name__=='__main__':
    config=json.loads(sys.stdin.buffer.read(128*1024));result=run(config)
    encoded = json.dumps(result, ensure_ascii=False)
    if len(encoded.encode()) + len(config['marker']) + 1 > 512 * 1024:
        result = {'checks': [{'name': 'browser:evidence-limit', 'kind': 'accessibility',
            'status': 'error', 'details': '浏览器结果超过512 KiB，证据不完整；请缩小本轮页面范围',
            'evidence_complete': False}], 'pages': [], 'evidence_complete': False}
        encoded = json.dumps(result, ensure_ascii=False)
    print(config['marker'] + encoded)
