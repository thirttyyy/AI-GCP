"""上传文件：校验、提取文字、按文件名与正文推测类别和版本。不碰数据库，便于测试。

支持 PDF（pypdf）、Word .docx（标准库 zipfile 解析）、纯文本 .txt / .md。
- 扫描件 PDF 没有文字层，提取结果为空时明确提示"可能是扫描件"，AI 不会假装读过它（暂不做 OCR）。
- 旧版 .doc、图片等格式直接拒绝，提示另存为 .docx 或 PDF。
- 提取的文字是 AI 预检与原文逐字核对的唯一来源；原件另存，供下载与稽查。
"""
from __future__ import annotations

import hashlib
import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from xml.etree import ElementTree

ALLOWED = {".pdf": "PDF", ".docx": "Word", ".txt": "文本", ".md": "文本"}
MAX_BYTES = 10 * 1024 * 1024            # base64 in JSON stays under nginx client_max_body_size 20m
MAX_CHARS = 80_000
DOC_KINDS = ("方案", "知情同意书", "研究者手册", "临床试验批准文件", "注册检验报告", "保险证明", "病例报告表样稿",
             "研究者资质", "合同", "人遗材料", "其他")
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class FileRejected(Exception):
    pass


@dataclass
class Extracted:
    text: str
    pages: int | None
    ok: bool                       # text layer found
    note: str = ""                 # shown to the uploader
    truncated: bool = False
    warnings: list[str] = field(default_factory=list)


def ext_of(name: str) -> str:
    m = re.search(r"(\.[A-Za-z0-9]+)$", name or "")
    return m[1].lower() if m else ""


def safe_name(name: str) -> str:
    base = re.sub(r"[\\/:*?\"<>|\x00-\x1f]+", "_", (name or "").strip()) or "file"
    return base[-120:]


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def check(name: str, data: bytes) -> str:
    ext = ext_of(name)
    if ext == ".doc":
        raise FileRejected("暂不支持旧版 Word（.doc），请另存为 .docx 或 PDF 后上传")
    if ext not in ALLOWED:
        raise FileRejected("只支持 PDF、Word（.docx）和文本文件（.txt / .md）")
    if not data:
        raise FileRejected("文件是空的")
    if len(data) > MAX_BYTES:
        raise FileRejected(f"文件超过 {MAX_BYTES // 1024 // 1024} MB")
    return ext


# PDF 字体常把常用字映射成康熙部首 / 部首补充区的码位（"⽰例" 实为 "示例"），不改正的话原文核对与检索都会失败。
# 康熙部首区（U+2F00–U+2FD5）有 NFKC 兼容分解；部首补充区只有少数有，常用简化部首在此补齐。
_RADICAL_SUPPLEMENT = str.maketrans({
    "\u2ec4": "西", "\u2ec5": "见", "\u2ec6": "角", "\u2ec9": "贝", "\u2eca": "足", "\u2ecb": "车", "\u2ed1": "長",
    "\u2ed3": "长", "\u2ed4": "门", "\u2ed8": "青", "\u2eda": "页", "\u2edb": "风", "\u2edc": "飞", "\u2edd": "食",
    "\u2ee2": "马", "\u2ee3": "骨", "\u2ee4": "鬼", "\u2ee5": "鱼", "\u2ee6": "鸟", "\u2ee8": "麦", "\u2ee9": "黄",
    "\u2eec": "齐", "\u2eee": "齿", "\u2ef0": "龙", "\u2ea0": "民"})
_SPACES = re.compile("[\u00a0\u2000-\u200a\u202f\u205f\u3000]")


def fix_cjk(text: str) -> str:
    text = re.sub("[\u2f00-\u2fdf\u2e80-\u2eff]", lambda m: unicodedata.normalize("NFKC", m[0]), text)
    return text.translate(_RADICAL_SUPPLEMENT)


def _tidy(text: str) -> str:
    text = fix_cjk(text.replace("\r\n", "\n").replace("\r", "\n"))
    text = _SPACES.sub(" ", text)
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _docx_text(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            xml = z.read("word/document.xml")
    except (zipfile.BadZipFile, KeyError) as e:
        raise FileRejected("无法打开这个 Word 文件（可能已损坏或不是 .docx）") from e
    root = ElementTree.fromstring(xml)
    lines: list[str] = []
    for p in root.iter(_W + "p"):
        parts = []
        for node in p.iter():
            if node.tag == _W + "t" and node.text:
                parts.append(node.text)
            elif node.tag == _W + "tab":
                parts.append("\t")
            elif node.tag in (_W + "br", _W + "cr"):
                parts.append("\n")
        lines.append("".join(parts))
    return "\n".join(lines)


def _pdf_text(data: bytes) -> tuple[str, int, list[str]]:
    try:
        from pypdf import PdfReader
    except ImportError as e:                       # requirements.txt pins it; keep a clear message just in case
        raise FileRejected("服务器缺少 PDF 解析组件（pypdf）") from e
    warnings: list[str] = []
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            if not reader.decrypt(""):
                raise FileRejected("PDF 已加密，无法读取，请去除密码后上传")
            warnings.append("PDF 带有权限限制，已按只读方式提取文字")
        pages = [(pg.extract_text() or "") for pg in reader.pages]
    except FileRejected:
        raise
    except Exception as e:  # noqa: BLE001  (pypdf raises many types for broken files)
        raise FileRejected("无法读取这个 PDF（可能已损坏）") from e
    return "\n\n".join(pages), len(pages), warnings


def extract(name: str, data: bytes) -> Extracted:
    ext = check(name, data)
    pages: int | None = None
    warnings: list[str] = []
    if ext in (".txt", ".md"):
        for enc in ("utf-8-sig", "gb18030"):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise FileRejected("无法识别文本编码，请另存为 UTF-8")
    elif ext == ".docx":
        text = _docx_text(data)
    else:
        text, pages, warnings = _pdf_text(data)
    text = _tidy(text)
    meaningful = len(re.sub(r"\s", "", text))
    if ext == ".pdf" and meaningful < max(20, 15 * (pages or 1)):
        return Extracted("", pages, False, "没有提取到文字，可能是扫描件。AI 无法阅读这份文件的内容（暂不支持 OCR），"
                         "规则核查仍会把它计为已提交。", warnings=warnings)
    if not meaningful:
        return Extracted("", pages, False, "文件里没有文字内容。", warnings=warnings)
    truncated = len(text) > MAX_CHARS
    if truncated:
        text = text[:MAX_CHARS]
    note = f"已提取 {meaningful} 字" + (f"，{pages} 页" if pages else "") + ("；超过上限，只保留前 8 万字" if truncated else "")
    return Extracted(text, pages, True, note, truncated, warnings)


# ---------------- guesses (the uploader confirms them) ----------------
_KIND_RULES = (
    ("知情同意书", r"知情同意|ICF|[Ii]nformed\s*[Cc]onsent"),
    ("研究者手册", r"研究者手册|[Ii]nvestigator'?s?\s*[Bb]rochure|(?<![A-Za-z])IB(?![A-Za-z])"),
    ("病例报告表样稿", r"病例报告表|(?<![A-Za-z])e?CRF(?![A-Za-z])"),
    ("人遗材料", r"人遗|人类遗传资源|HGR"),
    ("保险证明", r"保险"),
    ("临床试验批准文件", r"临床试验批准|批准通知书|默示许可|受理通知|(?<![A-Za-z])IND(?![A-Za-z])"),
    ("注册检验报告", r"注册检验|检验报告"),
    ("研究者资质", r"简历|履历|GCP|资质|执业证|(?<![A-Za-z])CV(?![A-Za-z])"),
    ("合同", r"合同|协议书"),
    ("方案", r"方案|[Pp]rotocol"),
)


def guess_kind(name: str, text: str = "") -> str:
    """先看文件名，再看正文开头（标题）。猜不到返回"其他"，由上传人选择。"""
    stem = re.sub(r"\.[A-Za-z0-9]+$", "", name or "")
    head = (text or "")[:160]
    for source in (stem, head):
        for kind, pattern in _KIND_RULES:
            if re.search(pattern, source):
                return kind
    return "其他"


_VER = r"[Vv](?:er(?:sion)?\.?)?\s?(\d+(?:\.\d+){0,2})"


def norm_version(v: str) -> str:
    m = re.search(r"(\d+(?:\.\d+){0,2})", v or "")
    return f"v{m[1]}" if m else ""


def guess_version(name: str, text: str = "") -> str:
    m = re.search(r"(?<![A-Za-z])" + _VER + r"(?![\d.])", re.sub(r"\.[A-Za-z0-9]+$", "", name or ""))
    if m:
        return f"v{m[1]}"
    m = re.search(r"版本(?:号)?\s*[:：]?\s*" + _VER, (text or "")[:3000])
    return f"v{m[1]}" if m else ""
