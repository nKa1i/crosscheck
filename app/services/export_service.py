"""
Export service for generating CJK/Cyrillic/Latin-safe PDF and DOCX reports
from CrossCheck v2 AuditResult (with backwards compatibility for legacy v1).
"""
from __future__ import annotations

import io
import os
import re
from datetime import datetime
from xml.sax.saxutils import escape as xml_escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm, mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    HRFlowable,
    ListFlowable,
    ListItem,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor


# ── Multilingual Font Registration (Latin + Cyrillic/Kazakh + CJK) ───────────

DEFAULT_FONT = "Helvetica"
DEFAULT_FONT_BOLD = "Helvetica-Bold"
CJK_FONT = None

_UNICODE_FONT_CANDIDATES = [
    # Linux / Docker (DejaVu supports Latin + Russian + Kazakh Cyrillic)
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    # Windows Arial / Segoe UI (full Latin + Russian + Kazakh Cyrillic)
    (r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\arialbd.ttf"),
    (r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\segoeuib.ttf"),
]

for reg_path, bold_path in _UNICODE_FONT_CANDIDATES:
    if os.path.isfile(reg_path):
        try:
            pdfmetrics.registerFont(TTFont("CrossCheckSans", reg_path))
            if os.path.isfile(bold_path):
                pdfmetrics.registerFont(TTFont("CrossCheckSans-Bold", bold_path))
                DEFAULT_FONT_BOLD = "CrossCheckSans-Bold"
            else:
                DEFAULT_FONT_BOLD = "CrossCheckSans"
            DEFAULT_FONT = "CrossCheckSans"
            break
        except Exception:
            continue

# Always register ReportLab's built-in Chinese CID font so CJK quotes render cleanly on every OS
try:
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    CJK_FONT = "STSong-Light"
except Exception:
    CJK_FONT = None

_CJK_SPAN_RE = re.compile(r"([\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]+)")


def _rl_text(text: str) -> str:
    """XML-escape text and wrap CJK spans in STSong-Light so mixed EN/RU/KZ/ZH renders without missing glyphs."""
    safe = xml_escape(str(text or "")).replace("\n", "<br/>")
    if CJK_FONT and _CJK_SPAN_RE.search(safe):
        safe = _CJK_SPAN_RE.sub(rf'<font name="{CJK_FONT}">\1</font>', safe)
    return safe


# ── Palette ──────────────────────────────────────────────────────────────────

_PRIMARY = colors.HexColor("#0369A1")
_DARK = colors.HexColor("#0F172A")
_MUTED = colors.HexColor("#64748B")
_LIGHT_BG = colors.HexColor("#F8FAFC")
_HIGH_BG = colors.HexColor("#FEE2E2")
_HIGH_TXT = colors.HexColor("#991B1B")
_MED_BG = colors.HexColor("#FEF3C7")
_MED_TXT = colors.HexColor("#92400E")
_OK_BG = colors.HexColor("#DCFCE7")
_OK_TXT = colors.HexColor("#166534")
_BORDER = colors.HexColor("#E2E8F0")


def _is_v2(data: dict) -> bool:
    return isinstance(data, dict) and (
        data.get("schema_version") == "2.0"
        or "audit_summary" in data
        or "conflicts" in data
    )


def _fact_text(fact) -> str:
    if isinstance(fact, str):
        return fact.strip()
    if isinstance(fact, dict):
        return (fact.get("text") or "").strip()
    return str(fact or "").strip()


def _fact_source(fact) -> str:
    if isinstance(fact, dict):
        return (fact.get("source") or "").strip()
    return ""


# ═════════════════════════════════════════════════════════════════════════════
# PDF GENERATION
# ═════════════════════════════════════════════════════════════════════════════

def generate_pdf(data: dict, language: str = "en") -> bytes:
    """Generate a CrossCheck Audit Report PDF (supports v2 AuditResult and legacy v1)."""
    if not _is_v2(data):
        return _generate_legacy_pdf(data)

    summary = data.get("audit_summary") or {}
    conflicts = data.get("conflicts") or []
    ambiguities = data.get("missing_and_ambiguous") or []
    spec = data.get("unified_spec") or {}
    draft = data.get("clarification_draft") or {}
    meta = data.get("metadata") or {}
    counts = summary.get("conflict_counts") or {}

    project_name = summary.get("project_name") or spec.get("project_name") or "CrossCheck Audit Report"
    risk_score = summary.get("risk_score", 0)
    risk_level = str(summary.get("risk_level", "low")).upper()

    buf = io.BytesIO()
    pdf = SimpleDocTemplate(
        buf,
        pagesize=A4,
        topMargin=1.8 * cm,
        bottomMargin=1.8 * cm,
        leftMargin=2.0 * cm,
        rightMargin=2.0 * cm,
        title=f"CrossCheck Audit — {project_name}",
        author="CrossCheck AI",
    )

    styles = getSampleStyleSheet()
    s_brand = ParagraphStyle("CCBrand", parent=styles["Title"], fontName=DEFAULT_FONT_BOLD, fontSize=24, textColor=_PRIMARY, alignment=TA_CENTER, spaceAfter=4 * mm)
    s_cover = ParagraphStyle("CCCover", parent=styles["Title"], fontName=DEFAULT_FONT_BOLD, fontSize=17, textColor=_DARK, alignment=TA_CENTER, spaceAfter=6 * mm)
    s_sub = ParagraphStyle("CCSub", parent=styles["Normal"], fontName=DEFAULT_FONT, fontSize=10, textColor=_MUTED, alignment=TA_CENTER, spaceAfter=3 * mm)
    s_h2 = ParagraphStyle("CCH2", parent=styles["Heading2"], fontName=DEFAULT_FONT_BOLD, fontSize=13.5, textColor=_PRIMARY, spaceBefore=8 * mm, spaceAfter=3 * mm)
    s_body = ParagraphStyle("CCBody", parent=styles["Normal"], fontName=DEFAULT_FONT, fontSize=9.5, leading=13.5, textColor=_DARK, alignment=TA_JUSTIFY)
    s_small = ParagraphStyle("CCSmall", parent=styles["Normal"], fontName=DEFAULT_FONT, fontSize=8.5, leading=12, textColor=_MUTED)
    s_quote = ParagraphStyle("CCQuote", parent=styles["Normal"], fontName=DEFAULT_FONT, fontSize=8.5, leading=12, textColor=_DARK, backColor=_LIGHT_BG, leftIndent=4 * mm, borderPadding=4)

    story = []

    # ── Cover & Executive Summary ────────────────────────────────────────────
    story.append(Spacer(1, 14 * mm))
    story.append(Paragraph("CrossCheck", s_brand))
    story.append(Paragraph(_rl_text(project_name), s_cover))
    story.append(Paragraph(
        f"Cross-Language Spec &amp; Contract Conflict Audit &nbsp;|&nbsp; Generated {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        s_sub,
    ))
    story.append(HRFlowable(width="100%", thickness=1, color=_PRIMARY, spaceBefore=4 * mm, spaceAfter=6 * mm))

    # Executive KPI summary table
    kpi_data = [
        [
            Paragraph("<b>Risk Score</b>", s_small),
            Paragraph("<b>Conflicts</b>", s_small),
            Paragraph("<b>Ambiguities</b>", s_small),
            Paragraph("<b>Quote Grounding</b>", s_small),
        ],
        [
            Paragraph(f"<b>{risk_score}/100 ({risk_level})</b>", s_body),
            Paragraph(
                f"<b>{counts.get('total', len(conflicts))}</b> (H:{counts.get('high', 0)} / M:{counts.get('medium', 0)} / L:{counts.get('low', 0)})",
                s_body,
            ),
            Paragraph(f"<b>{len(ambiguities)}</b>", s_body),
            Paragraph(
                f"<b>{int(round(float(meta.get('verified_quotes_ratio', 1.0)) * 100))}%</b> "
                f"({meta.get('verified_quotes_count', 0)}/{meta.get('total_quotes_count', 0)})",
                s_body,
            ),
        ],
    ]
    kpi_tbl = Table(kpi_data, colWidths=[pdf.width / 4] * 4)
    kpi_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), _LIGHT_BG),
        ("GRID", (0, 0), (-1, -1), 0.5, _BORDER),
        ("PADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(kpi_tbl)
    story.append(Spacer(1, 5 * mm))

    verdict = summary.get("executive_verdict") or "Audit completed."
    story.append(Paragraph("Executive Verdict", s_h2))
    story.append(Paragraph(_rl_text(verdict), s_body))

    # Documents Analyzed table
    docs = summary.get("documents_analyzed") or []
    if docs:
        story.append(Paragraph("Documents Analyzed (Authority Hierarchy)", s_h2))
        doc_rows = [[
            Paragraph("<b>Filename</b>", s_small),
            Paragraph("<b>Language</b>", s_small),
            Paragraph("<b>Type</b>", s_small),
            Paragraph("<b>Rank</b>", s_small),
        ]]
        for d in docs:
            doc_rows.append([
                Paragraph(_rl_text(d.get("filename", "")), s_small),
                Paragraph(_rl_text(str(d.get("detected_language", "")).upper()), s_small),
                Paragraph(_rl_text(d.get("doc_type", "")), s_small),
                Paragraph(f"#{d.get('precedence_rank', 3)}", s_small),
            ])
        doc_tbl = Table(doc_rows, colWidths=[pdf.width * 0.48, pdf.width * 0.16, pdf.width * 0.22, pdf.width * 0.14])
        doc_tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), _LIGHT_BG),
            ("GRID", (0, 0), (-1, -1), 0.5, _BORDER),
            ("PADDING", (0, 0), (-1, -1), 5),
        ]))
        story.append(doc_tbl)

    # ── Conflicts Register ───────────────────────────────────────────────────
    story.append(Paragraph(f"Detected Conflicts ({len(conflicts)})", s_h2))
    if not conflicts:
        story.append(Paragraph("No cross-document contradictions detected.", s_body))
    else:
        for c in conflicts:
            sev = str(c.get("severity", "medium")).upper()
            resolved_tag = " [RESOLVED]" if c.get("resolved") else ""
            header_txt = f"[{c.get('id', 'C')}] {sev} · {str(c.get('category', '')).upper()} — {c.get('title', '')}{resolved_tag}"
            box_bg = _OK_BG if c.get("resolved") else (_HIGH_BG if sev == "HIGH" else _MED_BG)
            box_txt = _OK_TXT if c.get("resolved") else (_HIGH_TXT if sev == "HIGH" else _MED_TXT)
            s_ch = ParagraphStyle("CCHdr", parent=s_body, fontName=DEFAULT_FONT_BOLD, textColor=box_txt, backColor=box_bg, borderPadding=4, spaceBefore=3 * mm, spaceAfter=2 * mm)
            story.append(Paragraph(_rl_text(header_txt), s_ch))
            if c.get("explanation"):
                story.append(Paragraph(_rl_text(c["explanation"]), s_body))
            for ev in c.get("evidence") or []:
                ver_mark = "✓ Verified" if ev.get("verified_in_source") else "Unverified"
                loc = f" ({ev['location']})" if ev.get("location") else ""
                norm = f" → {ev['normalized_value']}" if ev.get("normalized_value") else ""
                q_line = f"{ev.get('file', '')}{loc} [{ver_mark}]: \"{ev.get('original_quote', '')}\"{norm}"
                story.append(Paragraph(_rl_text(q_line), s_quote))
            if c.get("impact"):
                story.append(Paragraph(f"<b>Impact:</b> {_rl_text(c['impact'])}", s_small))
            if c.get("chosen_resolution"):
                story.append(Paragraph(f"<b>Chosen Resolution:</b> {_rl_text(c['chosen_resolution'])}", s_small))
            elif c.get("recommended_resolution"):
                story.append(Paragraph(f"<b>Recommended Resolution:</b> {_rl_text(c['recommended_resolution'])}", s_small))

    # ── Missing & Ambiguous Clauses ──────────────────────────────────────────
    if ambiguities:
        story.append(Paragraph(f"Missing &amp; Ambiguous Clauses ({len(ambiguities)})", s_h2))
        for a in ambiguities:
            title_line = f"[{a.get('id', 'A')}] {str(a.get('severity', 'medium')).upper()} — {a.get('title', '')}"
            story.append(Paragraph(f"<b>{_rl_text(title_line)}</b>", s_body))
            if a.get("description"):
                story.append(Paragraph(_rl_text(a["description"]), s_body))
            if a.get("suggested_clause"):
                story.append(Paragraph(f"<i>Suggested clause:</i> {_rl_text(a['suggested_clause'])}", s_small))
            story.append(Spacer(1, 2 * mm))

    # ── Unified Spec ─────────────────────────────────────────────────────────
    if spec:
        story.append(PageBreak())
        story.append(Paragraph("Unified Master Specification", s_h2))
        if spec.get("project_overview"):
            story.append(Paragraph(_rl_text(spec["project_overview"]), s_body))
            story.append(Spacer(1, 2 * mm))
        for label, key in [
            ("Budget", "budget"),
            ("Timeline", "timeline"),
            ("Technical Solution", "technical_solution"),
            ("Architecture", "architecture"),
        ]:
            val = spec.get(key)
            txt = _fact_text(val)
            if txt and txt.lower() != "no data":
                src = _fact_source(val)
                suffix = f" [{src}]" if src else ""
                story.append(Paragraph(f"<b>{label}:</b> {_rl_text(txt + suffix)}", s_body))
        for label, key in [
            ("Goals", "goals"),
            ("Requirements", "requirements"),
            ("Team", "team"),
            ("Risks", "risks"),
        ]:
            items = spec.get(key) or []
            if items:
                story.append(Paragraph(f"<b>{label}</b>", s_body))
                bullets = [
                    ListItem(Paragraph(_rl_text(_fact_text(it) + (f" [{_fact_source(it)}]" if _fact_source(it) else "")), s_body))
                    for it in items
                    if _fact_text(it)
                ]
                if bullets:
                    story.append(ListFlowable(bullets, bulletType="bullet"))

    # ── Bilingual Clarification Draft ────────────────────────────────────────
    if draft and (draft.get("english_body") or draft.get("chinese_body")):
        story.append(Paragraph("Client Clarification Draft (Bilingual EN / ZH)", s_h2))
        if draft.get("subject"):
            story.append(Paragraph(f"<b>Subject:</b> {_rl_text(draft['subject'])}", s_body))
            story.append(Spacer(1, 2 * mm))
        if draft.get("english_body"):
            story.append(Paragraph("<b>English Draft</b>", s_small))
            story.append(Paragraph(_rl_text(draft["english_body"]), s_quote))
            story.append(Spacer(1, 3 * mm))
        if draft.get("chinese_body"):
            story.append(Paragraph("<b>Chinese Draft (中文澄清函)</b>", s_small))
            story.append(Paragraph(_rl_text(draft["chinese_body"]), s_quote))

    # ── Audit Metadata & Agent Trace ─────────────────────────────────────────
    story.append(Spacer(1, 6 * mm))
    story.append(HRFlowable(width="100%", thickness=0.6, color=_BORDER, spaceAfter=3 * mm))
    story.append(Paragraph(
        f"Provider: {_rl_text(meta.get('provider', 'N/A'))} &nbsp;|&nbsp; "
        f"Model: {_rl_text(meta.get('model_name', 'N/A'))} &nbsp;|&nbsp; "
        f"Tokens: {meta.get('total_tokens', 0):,} &nbsp;|&nbsp; "
        f"Duration: {meta.get('duration_ms', 0):,} ms",
        s_small,
    ))

    pdf.build(story)
    return buf.getvalue()


def _generate_legacy_pdf(data: dict) -> bytes:
    """Backwards-compatible minimal PDF export for legacy v1 NeuralDocs JSON."""
    doc_data = data.get("document_extended") or data.get("document") or {}
    buf = io.BytesIO()
    pdf = SimpleDocTemplate(buf, pagesize=A4, title="CrossCheck Legacy Export")
    styles = getSampleStyleSheet()
    s_body = ParagraphStyle("LegacyBody", parent=styles["Normal"], fontName=DEFAULT_FONT, fontSize=10, leading=14)
    story = [Paragraph("<b>CrossCheck Report</b>", s_body), Spacer(1, 4 * mm)]
    for k, v in doc_data.items():
        if isinstance(v, list):
            story.append(Paragraph(f"<b>{_rl_text(k)}</b>", s_body))
            for item in v:
                story.append(Paragraph(f"• {_rl_text(_fact_text(item))}", s_body))
        else:
            story.append(Paragraph(f"<b>{_rl_text(k)}:</b> {_rl_text(_fact_text(v))}", s_body))
    pdf.build(story)
    return buf.getvalue()


# ═════════════════════════════════════════════════════════════════════════════
# DOCX GENERATION
# ═════════════════════════════════════════════════════════════════════════════

def _shade_run(run, hex_color: str):
    shading = OxmlElement("w:shd")
    shading.set(qn("w:fill"), hex_color)
    shading.set(qn("w:val"), "clear")
    run._element.rPr.append(shading)


def generate_docx(data: dict, language: str = "en") -> bytes:
    """Generate a CrossCheck Audit Report DOCX (full Unicode EN/ZH/RU/KZ native support)."""
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(10.5)

    if not _is_v2(data):
        doc_data = data.get("document_extended") or data.get("document") or {}
        doc.add_heading("CrossCheck Report", level=1)
        for k, v in doc_data.items():
            doc.add_heading(str(k), level=2)
            if isinstance(v, list):
                for item in v:
                    doc.add_paragraph(_fact_text(item), style="List Bullet")
            else:
                doc.add_paragraph(_fact_text(v))
        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue()

    summary = data.get("audit_summary") or {}
    conflicts = data.get("conflicts") or []
    ambiguities = data.get("missing_and_ambiguous") or []
    spec = data.get("unified_spec") or {}
    draft = data.get("clarification_draft") or {}
    meta = data.get("metadata") or {}
    counts = summary.get("conflict_counts") or {}

    project_name = summary.get("project_name") or spec.get("project_name") or "CrossCheck Audit Report"

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run("CrossCheck — Spec & Contract Conflict Audit")
    r.bold = True
    r.font.size = Pt(20)
    r.font.color.rgb = RGBColor(0x03, 0x69, 0xA1)

    p2 = doc.add_paragraph()
    p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r2 = p2.add_run(
        f"{project_name}\n"
        f"Risk Score: {summary.get('risk_score', 0)}/100 ({str(summary.get('risk_level', 'low')).upper()})  |  "
        f"Conflicts: {counts.get('total', len(conflicts))}  |  "
        f"Verified Quotes: {meta.get('verified_quotes_count', 0)}/{meta.get('total_quotes_count', 0)}"
    )
    r2.font.size = Pt(11)

    doc.add_heading("Executive Verdict", level=2)
    doc.add_paragraph(summary.get("executive_verdict") or "Audit completed.")

    docs = summary.get("documents_analyzed") or []
    if docs:
        doc.add_heading("Documents Analyzed", level=2)
        tbl = doc.add_table(rows=1, cols=4)
        hdr = tbl.rows[0].cells
        hdr[0].text, hdr[1].text, hdr[2].text, hdr[3].text = "Filename", "Language", "Type", "Precedence"
        for d in docs:
            row = tbl.add_row().cells
            row[0].text = str(d.get("filename", ""))
            row[1].text = str(d.get("detected_language", "")).upper()
            row[2].text = str(d.get("doc_type", ""))
            row[3].text = f"#{d.get('precedence_rank', 3)}"

    doc.add_heading(f"Detected Conflicts ({len(conflicts)})", level=2)
    if not conflicts:
        doc.add_paragraph("No cross-document contradictions detected.")
    for c in conflicts:
        cp = doc.add_paragraph()
        sev = str(c.get("severity", "medium")).upper()
        tag = " [RESOLVED]" if c.get("resolved") else ""
        run = cp.add_run(f"[{c.get('id', 'C')}] {sev} · {c.get('category', '').upper()} — {c.get('title', '')}{tag}")
        run.bold = True
        _shade_run(run, "DCFCE7" if c.get("resolved") else ("FEE2E2" if sev == "HIGH" else "FEF3C7"))

        if c.get("explanation"):
            doc.add_paragraph(c["explanation"])
        for ev in c.get("evidence") or []:
            ver = "✓ Verified" if ev.get("verified_in_source") else "Unverified"
            loc = f" ({ev['location']})" if ev.get("location") else ""
            norm = f" → {ev['normalized_value']}" if ev.get("normalized_value") else ""
            doc.add_paragraph(
                f"{ev.get('file', '')}{loc} [{ver}]: \"{ev.get('original_quote', '')}\"{norm}",
                style="List Bullet",
            )
        if c.get("chosen_resolution"):
            doc.add_paragraph(f"Chosen Resolution: {c['chosen_resolution']}")
        elif c.get("recommended_resolution"):
            doc.add_paragraph(f"Recommended Resolution: {c['recommended_resolution']}")

    if ambiguities:
        doc.add_heading(f"Missing & Ambiguous Clauses ({len(ambiguities)})", level=2)
        for a in ambiguities:
            doc.add_paragraph(f"[{a.get('id', 'A')}] {a.get('title', '')}: {a.get('description', '')}", style="List Bullet")

    if draft and (draft.get("english_body") or draft.get("chinese_body")):
        doc.add_heading("Client Clarification Draft (EN / ZH)", level=2)
        if draft.get("subject"):
            doc.add_paragraph(f"Subject: {draft['subject']}")
        if draft.get("english_body"):
            doc.add_heading("English Draft", level=3)
            doc.add_paragraph(draft["english_body"])
        if draft.get("chinese_body"):
            doc.add_heading("Chinese Draft (中文澄清函)", level=3)
            doc.add_paragraph(draft["chinese_body"])

    doc.add_heading("Audit Metadata", level=2)
    doc.add_paragraph(
        f"Provider: {meta.get('provider', 'N/A')} | Model: {meta.get('model_name', 'N/A')} | "
        f"Tokens: {meta.get('total_tokens', 0):,} | Duration: {meta.get('duration_ms', 0):,} ms"
    )

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
