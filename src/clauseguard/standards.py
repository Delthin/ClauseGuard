"""Versioned user documents are review obligations, never fabricated automatic rules."""
import hashlib
import re
from .inputs import _text,_web

def source_standard(document):
    return {'name': document['title'], 'version': document['version'],
            'source_url': document['source_url'], 'license': '用户提供的版本化原文',
            'requirements': [], 'document': document, 'review_requirements': document['requirements']}


def _markdown_sections(text, title):
    from markdown_it import MarkdownIt
    lines = text.splitlines(); tokens = MarkdownIt("commonmark").parse(text)
    headings = []; parents = []
    for index, token in enumerate(tokens):
        if token.type != "heading_open" or token.level != 0: continue
        level = int(token.tag[1:]); heading = tokens[index + 1].content
        while parents and parents[-1][0] >= level: parents.pop()
        parents.append((level, heading))
        headings.append((token.map[0], token.map[1], " / ".join(item[1] for item in parents)))
    if not headings:
        excluded = set()
        for token in tokens:
            if token.map and (token.type in {"fence", "code_block", "html_block"} or (token.level > 0 and token.type != "inline")):
                excluded.update(range(*token.map))
        for index, line in enumerate(lines):
            if index in excluded: continue
            match = re.match(r"^(?:\d+\.\d+(?:\.\d+)*[.)、]\s+|第[一二三四五六七八九十百0-9]+条\s*)(.+)$", line)
            if match: headings.append((index, index, match[1]))
    if not headings:
        headings = [(t.map[0], t.map[0], lines[t.map[0]].strip()) for t in tokens
                    if t.type == "list_item_open" and t.level == 1 and t.markup in {".", ")"}]
    if not headings: return [(0, title, len(lines))]
    if any(line.strip() for line in lines[:headings[0][0]]):
        headings.insert(0, (0, 0, title + " · 前言"))
    sections = []
    for index, (start, body, heading) in enumerate(headings):
        end = headings[index + 1][0] if index + 1 < len(headings) else len(lines)
        if any(line.strip() for line in lines[body:end]): sections.append((start, heading, end))
    if not sections: raise ValueError("条款只有标题，请填写需要遵照的正文")
    return sections

def _legacy_sections(lines, title, parser_version):
    heads=[]
    fence = None
    parents = []
    for number,line in enumerate(lines):
        if parser_version == 2:
            marker = re.match(r"^\s*(`{3,}|~{3,})", line)
            if marker:
                if fence is None: fence = (marker[1][0], len(marker[1]))
                elif marker[1][0] == fence[0] and len(marker[1]) >= fence[1] and not line[marker.end():].strip(): fence = None
                continue
            if fence is not None: continue
        match=re.match(r'^(?:#{1,6}\s+|\d+(?:\.\d+)*[.)、]?\s+|第[一二三四五六七八九十百0-9]+条\s*)(.+)$',line.strip())
        if parser_version == 2:
            match = re.match(r"^(?:#{1,6}\s+|\d+(?:\.\d+)*[.)、]\s+|第[一二三四五六七八九十百0-9]+条\s*)(.+)$", line.strip())
        if match:
            heading = match.group(1).strip()
            if parser_version == 2 and line.strip().startswith("#"):
                level = len(line.strip().split()[0])
                while parents and parents[-1][0] >= level: parents.pop()
                parents.append((level, heading))
                heading = " / ".join(item[1] for item in parents)
            heads.append((number, heading))
    if not heads:heads=[(0,title)]
    elif heads[0][0]>0:heads.insert(0,(0,title+' · 前言'))
    sections = [(start, heading, heads[index + 1][0] if index + 1 < len(heads) else len(lines))
                for index, (start, heading) in enumerate(heads)]
    if parser_version == 2:
        sections = [(start, heading, end) for start, heading, end in sections
                    if any(line.strip() for line in lines[start + 1:end])
                    or not re.match(r"^#{1,6}\s+", lines[start].strip())]
        if not sections: raise ValueError("条款只有标题，请填写需要遵照的正文")
    return sections


def import_document(value):
    if not isinstance(value,dict):raise ValueError('条款文档须包含名称、版本和正文')
    title=_text(value.get('title'),'document title',200);version=_text(value.get('version'),'document version',200)
    text=_text(value.get('text'),'document text',512 * 1024);url=value.get('source_url') or ''
    if url:_web(url)
    parser_version = value.get("parser_version", 1 if "sha256" in value else 3)
    if type(parser_version) is not int or parser_version not in (1, 2, 3): raise ValueError("未知条款拆分版本")
    if parser_version == 3: text = value["text"]
    lines = text.splitlines()
    sections = _markdown_sections(text, title) if parser_version == 3 else _legacy_sections(lines, title, parser_version)
    if len(sections) > 512: raise ValueError('单份规范最多解析 512 个章节，请分卷导入')
    requirements=[]
    for index,(start,heading,end) in enumerate(sections):
        excerpt='\n'.join(lines[start:end]).strip()
        _text(excerpt,'clause text',512 * 1024)
        requirements.append({'id':f'DOC-{index+1:03d}','title':heading[:200],'text':excerpt,'version':version,'source_url':url,
            'document_title':title,'line_start':start+1,'line_end':end,'classification':'source_review'})
    result = {'title':title,'version':version,'source_url':url,'text':text,'sha256':hashlib.sha256(text.encode()).hexdigest(),'requirements':requirements}
    if parser_version != 1: result['parser_version'] = parser_version
    return result
