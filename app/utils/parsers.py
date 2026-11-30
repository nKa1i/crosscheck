"""
Multilingual file parsers and document metadata inference for CrossCheck.

Supports PDF (PyMuPDF primary for high-accuracy CJK/Cyrillic/Kazakh layout
preservation, pypdf fallback), DOCX (paragraphs + tables), Python (AST),
Java, JSON, Markdown, TXT, YAML, CSV, and other UTF-8 text/code formats.
"""
from __future__ import annotations

import ast
import csv
import io
import json
import re
from dataclasses import dataclass

from app.models.audit import DocType


@dataclass
class ParsedDocument:
    filename: str
    content: str
    detected_language: str
    doc_type: DocType
    precedence_rank: int
    char_count: int
    page_count: int
    is_scanned: bool = False


# ── Language Detection (Deterministic Unicode Script Analysis) ───────────────

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_CYRILLIC_RE = re.compile(r"[\u0400-\u04ff]")
_KAZAKH_SPECIFIC_RE = re.compile(r"[әғқңөұүһіӘҒҚҢӨҰҮҺІ]")
_LATIN_RE = re.compile(r"[A-Za-z]")


def detect_language(text: str) -> str:
    """Detect primary language among zh, kk, ru, en, or mixed using script statistics."""
    if not text or not text.strip():
        return "en"

    cjk = len(_CJK_RE.findall(text))
    cyr = len(_CYRILLIC_RE.findall(text))
    kk_chars = len(_KAZAKH_SPECIFIC_RE.findall(text))
    lat = len(_LATIN_RE.findall(text))

    # Weight CJK chars higher since each hanzi carries ~1 word of meaning
    cjk_weight = cjk * 3
    total = cjk_weight + cyr + lat
    if total == 0:
        return "en"

    cjk_share = cjk_weight / total
    cyr_share = cyr / total
    lat_share = lat / total

    # Identify mixed-language docs when two scripts both carry significant share
    active_scripts = sum(1 for share in (cjk_share, cyr_share, lat_share) if share >= 0.25)
    if active_scripts >= 2:
        return "mixed"

    if cjk_share >= max(cyr_share, lat_share) and cjk >= 4:
        return "zh"
    if cyr_share >= lat_share and cyr >= 4:
        # Kazakh uses distinct extended Cyrillic characters (ә, ғ, қ, ң, ө, ұ, ү, һ, і)
        if kk_chars >= 2 or (cyr > 0 and kk_chars / cyr >= 0.03):
            return "kk"
        return "ru"
    return "en"


# ── Document Type & Precedence Inference ─────────────────────────────────────

DOC_TYPE_PRECEDENCE: dict[DocType, int] = {
    "contract": 1,
    "sow": 2,
    "tech_spec": 3,
    "proposal": 4,
    "source_code": 4,
    "chat_notes": 5,
    "other": 5,
}

_CODE_EXTS = {
    ".py", ".js", ".ts", ".jsx", ".tsx", ".java", ".go", ".rs",
    ".cpp", ".c", ".h", ".yaml", ".yml", ".toml", ".json",
}


def infer_doc_type_and_precedence(filename: str, text: str = "") -> tuple[DocType, int]:
    """Infer document category and authority precedence rank (1 = highest)."""
    fname = (filename or "").lower()
    sample = (text or "")[:1500].lower()

    for ext in _CODE_EXTS:
        if fname.endswith(ext):
            return "source_code", DOC_TYPE_PRECEDENCE["source_code"]

    if any(k in fname for k in ("contract", "agreement", "msa", "nda", "договор", "контракт", "шарт", "合同", "协议")):
        return "contract", DOC_TYPE_PRECEDENCE["contract"]
    if any(k in fname for k in ("sow", "statement_of_work", "statement-of-work", "тз", "техзадание", "工作说明书", "任务书")):
        return "sow", DOC_TYPE_PRECEDENCE["sow"]
    if any(k in fname for k in ("spec", "srs", "prd", "arch", "architecture", "design", "специфик", "规格", "架构")):
        return "tech_spec", DOC_TYPE_PRECEDENCE["tech_spec"]
    if any(k in fname for k in ("proposal", "quote", "offer", "pitch", "кп", "предложен", "方案", "报价", "建议书")):
        return "proposal", DOC_TYPE_PRECEDENCE["proposal"]
    if any(k in fname for k in ("chat", "wechat", "telegram", "slack", "note", "meeting", "minutes", "email", "mail", "переписк", "заметк", "纪要", "聊天", "邮件")):
        return "chat_notes", DOC_TYPE_PRECEDENCE["chat_notes"]

    # Content-based fallback
    if any(k in sample for k in ("master services agreement", "this agreement", "настоящий договор", "甲方", "乙方", "本合同")):
        return "contract", DOC_TYPE_PRECEDENCE["contract"]
    if any(k in sample for k in ("statement of work", "техническое задание", "交付清单", "验收标准")):
        return "sow", DOC_TYPE_PRECEDENCE["sow"]
    if any(k in sample for k in ("proposal", "коммерческое предложение", "项目建议书", "报价方案")):
        return "proposal", DOC_TYPE_PRECEDENCE["proposal"]
    if any(k in sample for k in ("meeting notes", "wechat", "telegram", "会议纪要", "沟通记录")):
        return "chat_notes", DOC_TYPE_PRECEDENCE["chat_notes"]

    return "other", DOC_TYPE_PRECEDENCE["other"]


# ── File Parsers ─────────────────────────────────────────────────────────────

def _parse_docx(content: bytes) -> tuple[str, int]:
    """Extract paragraphs + table cell text from a .docx file."""
    try:
        from docx import Document
    except ImportError:
        return content.decode("utf-8", errors="ignore"), 1
    try:
        doc = Document(io.BytesIO(content))
    except Exception as e:
        return f"[DOCX parse error: {e}]", 1
    out = []
    for p in doc.paragraphs:
        t = p.text.strip()
        if t:
            out.append(t)
    for tbl in doc.tables:
        for row in tbl.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                out.append(" | ".join(cells))
    return "\n".join(out), 1


def _parse_pdf_with_meta(content: bytes) -> tuple[str, int, bool]:
    """
    Extract text per page from a PDF using PyMuPDF (fitz) first for superior
    CJK / Cyrillic / Kazakh layout fidelity, with pypdf fallback.
    Returns (extracted_text, page_count, is_scanned).
    """
    # Primary: PyMuPDF
    try:
        import pymupdf  # type: ignore

        doc = pymupdf.open(stream=content, filetype="pdf")
        page_count = len(doc)
        out = []
        empty_pages = 0
        for i, page in enumerate(doc, 1):
            t = (page.get_text("text", sort=True) or "").strip()
            if t:
                out.append(f"--- page {i} ---\n{t}")
            else:
                empty_pages += 1
        doc.close()
        is_scanned = page_count > 0 and empty_pages == page_count
        return "\n\n".join(out), max(page_count, 1), is_scanned
    except ImportError:
        pass
    except Exception:
        # Fall through to pypdf if fitz encounters an unusual PDF structure
        pass

    # Fallback: pypdf
    try:
        from pypdf import PdfReader
    except ImportError:
        return "[PDF parser not installed]", 1, False
    try:
        reader = PdfReader(io.BytesIO(content))
    except Exception as e:
        return f"[PDF parse error: {e}]", 1, False
    page_count = len(reader.pages)
    out = []
    empty_pages = 0
    for i, page in enumerate(reader.pages, 1):
        try:
            t = (page.extract_text() or "").strip()
        except Exception:
            t = ""
        if t:
            out.append(f"--- page {i} ---\n{t}")
        else:
            empty_pages += 1
    is_scanned = page_count > 0 and empty_pages == page_count
    return "\n\n".join(out), max(page_count, 1), is_scanned


def _parse_pdf(content: bytes) -> str:
    text, _, _ = _parse_pdf_with_meta(content)
    return text


def _parse_python(source: str) -> str:
    """AST-based extraction: docstring, imports, UPPER_CASE constants, class/function signatures."""
    out = []
    try:
        tree = ast.parse(source)
    except Exception:
        keep = [
            ln for ln in source.splitlines()
            if ln.strip().startswith("#") or '"""' in ln or "'''" in ln
        ]
        return "\n".join(keep)

    mod_doc = ast.get_docstring(tree)
    if mod_doc:
        out.append(f'"""{mod_doc}"""')

    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            try:
                out.append(ast.unparse(node))
            except Exception:
                pass
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id.isupper():
                    try:
                        out.append(ast.unparse(node))
                    except Exception:
                        pass
                    break
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            try:
                args = ast.unparse(node.args)
            except Exception:
                args = "..."
            out.append(f"def {node.name}({args}):")
            d = ast.get_docstring(node)
            if d:
                out.append(f'    """{d}"""')
        elif isinstance(node, ast.ClassDef):
            bases = ""
            try:
                bases = ", ".join(ast.unparse(b) for b in node.bases)
            except Exception:
                pass
            out.append(f"class {node.name}({bases}):")
            d = ast.get_docstring(node)
            if d:
                out.append(f'    """{d}"""')
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    try:
                        args = ast.unparse(sub.args)
                    except Exception:
                        args = "..."
                    out.append(f"    def {sub.name}({args}):")
                    sd = ast.get_docstring(sub)
                    if sd:
                        out.append(f'        """{sd}"""')
    return "\n".join(out)


_JAVA_SIG_RE = re.compile(
    r"^\s*(?:public|private|protected|static|final|abstract|synchronized|\s)*"
    r"[\w<>\[\],\s]+\s+\w+\s*\([^)]*\)\s*(?:throws[\w\s,]+)?\s*[{;]",
    re.MULTILINE,
)
_JAVA_CLASS_RE = re.compile(
    r"^\s*(?:public|private|protected|abstract|final|\s)*"
    r"(?:class|interface|enum)\s+\w+[^{]*\{",
    re.MULTILINE,
)


def _parse_java(source: str) -> str:
    """Regex-based extraction: package, imports, javadoc/comments, class headers, method signatures."""
    out = []
    for m in re.finditer(r"^\s*(package|import)\s+[^;]+;", source, re.MULTILINE):
        out.append(m.group(0).strip())
    for m in re.finditer(r"/\*\*.*?\*/", source, re.DOTALL):
        out.append(m.group(0))
    for m in re.finditer(r"//[^\n]{6,}", source):
        out.append(m.group(0).strip())
    for m in _JAVA_CLASS_RE.finditer(source):
        out.append(m.group(0).rstrip("{").strip())
    for m in _JAVA_SIG_RE.finditer(source):
        sig = m.group(0).rstrip("{;").strip()
        if re.match(r"^\s*(if|for|while|switch|catch|return)\b", sig):
            continue
        out.append(sig)
    return "\n".join(out)


def _flatten_json(content: bytes) -> str:
    """Convert JSON into flat 'key: value' lines."""
    try:
        data = json.loads(content.decode("utf-8", errors="ignore"))
    except Exception:
        return content.decode("utf-8", errors="ignore")

    lines: list[str] = []

    def _walk(obj, prefix: str = ""):
        if isinstance(obj, dict):
            for k, v in obj.items():
                new_prefix = f"{k}: " if not prefix else f"{prefix}{k}: "
                _walk(v, new_prefix)
        elif isinstance(obj, list):
            for item in obj:
                _walk(item, prefix)
        else:
            val = str(obj).strip()
            if val:
                lines.append(f"{prefix}{val}" if prefix else val)

    _walk(data)
    return "\n".join(lines)


def _parse_markdown(text: str) -> str:
    """Strip fenced code blocks and ASCII art while preserving prose, headings, and tables."""
    text = re.sub(r"```[\s\S]*?```", "", text)
    text = re.sub(r"~~~[\s\S]*?~~~", "", text)

    lines_out = []
    prev_blank = False
    for line in text.splitlines():
        stripped = line.strip()
        if re.match(r"^\|[\s\-\|:]+\|$", stripped):
            continue
        art_chars = sum(1 for c in stripped if c in "│├└─┐┘┌┤┬┴┼╔╗╚╝║═╠╣╦╩╬▼▲►◄")
        if stripped and art_chars / len(stripped) >= 0.4:
            continue
        if stripped == "":
            if not prev_blank:
                lines_out.append("")
            prev_blank = True
        else:
            lines_out.append(line.rstrip())
            prev_blank = False
    return "\n".join(lines_out).strip()


def _parse_csv(text: str) -> str:
    """Format CSV pricing/schedule tables cleanly as 'Row N | ColA: val | ColB: val'."""
    reader = list(csv.reader(io.StringIO(text)))
    if not reader:
        return text
    headers = [h.strip() for h in reader[0]]
    out: list[str] = []
    if len(reader) == 1:
        return " | ".join(headers)
    for row_idx, row in enumerate(reader[1:], 1):
        cells = []
        for col_idx, val in enumerate(row):
            v = val.strip()
            if not v:
                continue
            col_name = headers[col_idx] if col_idx < len(headers) and headers[col_idx] else f"Col{col_idx + 1}"
            cells.append(f"{col_name}: {v}")
        if cells:
            out.append(f"Row {row_idx} | " + " | ".join(cells))
    return "\n".join(out) if out else text


def extract_text(filename: str, content: bytes) -> str:
    """Backwards-compatible dispatcher returning extracted UTF-8 text."""
    return parse_document(filename, content).content


def parse_document(
    filename: str,
    content: bytes,
    precedence_override: int | None = None,
) -> ParsedDocument:
    """Parse an uploaded file and return text + language/type/precedence metadata."""
    name = (filename or "").lower()
    page_count = 1
    is_scanned = False

    try:
        if name.endswith(".docx"):
            text, page_count = _parse_docx(content)
        elif name.endswith(".pdf"):
            text, page_count, is_scanned = _parse_pdf_with_meta(content)
        else:
            raw_text = content.decode("utf-8", errors="ignore")
            if name.endswith(".py"):
                text = "[SOURCE CODE — extract technical_solution/architecture/config constraints]\n" + _parse_python(raw_text)
            elif name.endswith(".java"):
                text = "[SOURCE CODE — extract technical_solution/architecture/config constraints]\n" + _parse_java(raw_text)
            elif name.endswith(".json"):
                text = _flatten_json(content)
            elif name.endswith(".md"):
                text = _parse_markdown(raw_text)
            elif name.endswith(".csv"):
                text = _parse_csv(raw_text)
            else:
                text = raw_text
    except Exception as e:
        text = f"[parser error for {filename}: {e}]"

    lang = detect_language(text)
    doc_type, inferred_rank = infer_doc_type_and_precedence(filename, text)
    rank = precedence_override if precedence_override is not None else inferred_rank

    return ParsedDocument(
        filename=filename,
        content=text,
        detected_language=lang,
        doc_type=doc_type,
        precedence_rank=max(1, min(10, rank)),
        char_count=len(text),
        page_count=page_count,
        is_scanned=is_scanned,
    )
