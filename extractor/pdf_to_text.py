"""6.1 PDF → 纯文本，缓存到 {公司}/TXT/{原名}.txt（与源同名、可复用）。"""
import os
import re

import pdfplumber

from .log import get_logger

log = get_logger("extractor.pdf_to_text")

PAGE_RE = re.compile(r"=====PAGE:(\d+)=====")


def pdf_to_text(pdf_path, txt_path, force=False):
    """提取 PDF 各页文本，返回 list[str]（每页一个元素）；命中缓存则直接读回。"""
    if not force and os.path.exists(txt_path) and os.path.getsize(txt_path) > 0:
        log.info("复用文本缓存 %s", txt_path)
        return _read_pages(txt_path)

    log.info("提取 PDF 文本 %s", pdf_path)
    pages = []
    with pdfplumber.open(pdf_path) as pdf:
        for pg in pdf.pages:
            pages.append(pg.extract_text() or "")

    os.makedirs(os.path.dirname(txt_path), exist_ok=True)
    with open(txt_path, "w", encoding="utf-8") as f:
        for i, text in enumerate(pages, 1):
            f.write("\n\n=====PAGE:{:d}=====\n".format(i))
            f.write(text)
    log.info("已缓存文本 %s（%d 页）", txt_path, len(pages))
    return pages


def _read_pages(txt_path):
    with open(txt_path, encoding="utf-8") as f:
        content = f.read()
    parts = PAGE_RE.split(content)  # ['', '1', 'text1', '2', 'text2', ...]
    pages = []
    for i in range(1, len(parts), 2):
        pages.append(parts[i + 1].strip("\n") if i + 1 < len(parts) else "")
    return pages