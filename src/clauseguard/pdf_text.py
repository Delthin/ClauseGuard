"""Read PDF text in a short-lived local process without running document scripts."""
import json
import sys

import pypdfium2 as pdfium


def extract(data: bytes) -> list[str]:
    pages = []
    size = 0
    with pdfium.PdfDocument(data) as document:
        if len(document) > 200:
            raise ValueError("单次最多读取 200 页，请选择需要审查的章节。")
        for page in document:
            try:
                text = page.get_textpage().get_text_bounded().replace("\r\n", "\n").strip()
            finally:
                page.close()
            size += len(text)
            if size > 600_000:
                raise ValueError("PDF 文字过多，请拆出需要审查的章节。")
            pages.append(text)
    if not any(pages):
        raise ValueError("没有可提取的正文，扫描件请先识别文字。")
    return pages


if __name__ == "__main__":
    try:
        result = {"pages": extract(sys.stdin.buffer.read())}
    except pdfium.PdfiumError:
        result = {"error": "PDF 已加密或无法解析，请换用可复制文字的文件。"}
    except ValueError as exc:
        result = {"error": str(exc)}
    print(json.dumps(result))
