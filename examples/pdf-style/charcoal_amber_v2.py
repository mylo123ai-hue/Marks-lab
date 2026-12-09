"""Reusable, owner-facing Charcoal Amber V2 PDF renderer.

Input is either a normalized JSON report document or legacy Markdown text.
The renderer never loads HTML, images, templates, or URLs from report content.
"""
from __future__ import annotations

import html
import json
import math
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    BaseDocTemplate, Frame, KeepTogether, PageTemplate, PageBreak, Paragraph,
    Spacer, Table, TableStyle,
)

BG = colors.HexColor("#1C1C1C")
PANEL = colors.HexColor("#262626")
HEAD = colors.HexColor("#FFB000")
ACCENT = colors.HexColor("#FF8C00")
BODY = colors.HexColor("#D4D4D4")
MUTED = colors.HexColor("#8A8A8A")
RULE = colors.HexColor("#3A3A3A")
WARN_BG = colors.HexColor("#332A10")
PASS_BG = colors.HexColor("#1F2A14")
GREEN = colors.HexColor("#4A7A2A")
RED_BG = colors.HexColor("#331616")
RED = colors.HexColor("#B84A3A")
ORANGE_BG = colors.HexColor("#33230F")
ORANGE = colors.HexColor("#D9822B")
PAGE_W, PAGE_H = A4
MARGIN = 17 * mm
CONTENT_W = PAGE_W - 2 * MARGIN
MAX_INPUT_BYTES = 2 * 1024 * 1024
MAX_REPORT_BYTES = 1024 * 1024
MAX_COLLECTION_ITEMS = 500
MAX_TOTAL_ITEMS = 2000
MAX_NESTING_DEPTH = 12
MAX_TOTAL_TEXT = 512 * 1024
MAX_MARKDOWN_LINES = 5000
URL_RE = re.compile(r"(?i)\b(?:https?|file|ftp)://[^\s<>\]\[(){}]+")
SENSITIVE_URL_QUERY_RE = re.compile(
    r"(?i)([?&](?:token|access_token|refresh_token|session|cookie|password|passwd|"
    r"secret|auth|authorization|api[_-]?key|access[_-]?key|signature|sig|code)=)[^&#\s]+"
)
MARKDOWN_LINK_RE = re.compile(r"\[([^\]]{1,300})\]\((https?://[^\s)]+)\)")
SECRET_RE = re.compile(
    r"(?i)(?:\b(?:bearer\s+|api[_ -]?key\s*[:=]\s*|access[_ -]?token\s*[:=]\s*|"
    r"password\s*[:=]\s*)[A-Za-z0-9._~+/=-]{8,}|"
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|"
    r"xox[baprs]-[A-Za-z0-9-]{12,}|AIza[A-Za-z0-9_-]{30,})|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----)"
)
SOURCES_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s*(sources|references|provenance)\b", re.I)
DIAGNOSTIC_LINE_RE = re.compile(
    r"(?i)^\s*(?:sources?\s*:|source status\s*:|api endpoint\b|http\s*\d{3}\b|"
    r"provider fallback\b|retrieval diagnostic\b|parser error\b|stack trace\b|"
    r"internal file path\b|authorization header\b)"
)


@dataclass
class RenderState:
    include_sources: bool = False
    sources: list[tuple[str, str]] = field(default_factory=list)


def _styles() -> dict[str, ParagraphStyle]:
    base = ParagraphStyle("body", fontName="Helvetica", fontSize=9.5,
                          leading=14, textColor=BODY, spaceAfter=5,
                          splitLongWords=1, allowWidows=0, allowOrphans=0)
    return {
        "body": base,
        "title": ParagraphStyle("title", parent=base, fontName="Helvetica-Bold",
                                fontSize=25, leading=29, textColor=colors.white,
                                spaceAfter=4, keepWithNext=True),
        "subtitle": ParagraphStyle("subtitle", parent=base, fontSize=9,
                                   leading=12, textColor=MUTED, spaceAfter=13,
                                   keepWithNext=True),
        "h1": ParagraphStyle("h1", parent=base, fontName="Helvetica-Bold",
                             fontSize=14, leading=17, textColor=ACCENT,
                             spaceBefore=12, spaceAfter=6, keepWithNext=True),
        "h2": ParagraphStyle("h2", parent=base, fontName="Helvetica-Bold",
                             fontSize=11, leading=14, textColor=HEAD,
                             spaceBefore=8, spaceAfter=4, keepWithNext=True),
        "small": ParagraphStyle("small", parent=base, fontSize=8,
                                leading=10, textColor=MUTED, spaceAfter=3),
        "label": ParagraphStyle("label", parent=base, fontName="Helvetica-Bold",
                                fontSize=7.5, leading=9, textColor=MUTED,
                                spaceAfter=3),
        "metric": ParagraphStyle("metric", parent=base, fontName="Helvetica-Bold",
                                 fontSize=15, leading=18, textColor=colors.white,
                                 spaceAfter=2),
        "table": ParagraphStyle("table", parent=base, fontSize=8,
                                leading=10.5, spaceAfter=0),
        "th": ParagraphStyle("table-head", parent=base, fontName="Helvetica-Bold",
                             fontSize=8, leading=10.5, textColor=HEAD, spaceAfter=0),
        "bullet": ParagraphStyle("bullet", parent=base, leftIndent=13,
                                 firstLineIndent=-9, spaceAfter=3),
        "caption": ParagraphStyle("caption", parent=base, fontSize=7.5,
                                  leading=9.5, textColor=MUTED, spaceAfter=4),
    }


def _remember_link(state: RenderState, label: str, url: str) -> None:
    if not state.include_sources or len(state.sources) >= 100:
        return
    if not url.startswith("https://") or len(url) > 2048 or any(ord(c) < 32 for c in url):
        return
    try:
        parts = urlsplit(url)
        if not parts.hostname or parts.username or parts.password:
            return
        sensitive = re.compile(r"(?i)(?:token|secret|password|passwd|auth|credential|cookie|session|api[_-]?key|access[_-]?key|signature|\bsig\b|\bkey\b)")
        if any(sensitive.search(key) for key, _ in parse_qsl(parts.query, keep_blank_values=True)):
            return
    except ValueError:
        return
    pair = (label[:180], url[:2048])
    if pair not in state.sources:
        state.sources.append(pair)


def _inline(value: Any, state: RenderState) -> str:
    """Convert a small safe Markdown inline subset to ReportLab paragraph XML."""
    text = str(value or "")
    if SECRET_RE.search(text):
        text = SECRET_RE.sub("[redacted]", text)
    def link_repl(match: re.Match[str]) -> str:
        label, url = match.group(1), match.group(2).rstrip(".,;:")
        _remember_link(state, label, url)
        return label
    text = MARKDOWN_LINK_RE.sub(link_repl, text)
    # Bare URLs never appear in body text, including when source appendix is enabled.
    text = URL_RE.sub("", text)
    escaped = html.escape(text, quote=False)
    # Delimiters are removed as styling, so literal markdown markers cannot leak.
    escaped = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: "<b>" + (m.group(1) or m.group(2)) + "</b>", escaped)
    escaped = re.sub(r"(?<!\*)\*([^*\n]+?)\*(?!\*)|(?<!_)_([^_\n]+?)_(?!_)",
                     lambda m: "<i>" + (m.group(1) or m.group(2)) + "</i>", escaped)
    escaped = re.sub(r"`([^`\n]+?)`", lambda m: '<font name="Courier">' + m.group(1) + "</font>", escaped)
    return escaped.replace("\n", "<br/>")


def _p(value: Any, style: ParagraphStyle, state: RenderState) -> Paragraph:
    return Paragraph(_inline(value, state) or "&nbsp;", style)


def _box(flowables: list[Any], fill: colors.Color, border: colors.Color,
         width: float = CONTENT_W, padding: int = 9) -> Table:
    box = Table([[flowables]], colWidths=[width], hAlign="LEFT")
    box.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), fill),
        ("BOX", (0, 0), (-1, -1), .7, border),
        ("LEFTPADDING", (0, 0), (-1, -1), padding),
        ("RIGHTPADDING", (0, 0), (-1, -1), padding),
        ("TOPPADDING", (0, 0), (-1, -1), padding - 1),
        ("BOTTOMPADDING", (0, 0), (-1, -1), padding - 1),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    return box


def _table(rows: list[list[Any]], styles: dict[str, ParagraphStyle], state: RenderState,
           widths: list[float] | None = None) -> Table:
    if not rows:
        return Table([[""]], colWidths=[CONTENT_W])
    col_count = max(1, max(len(row) for row in rows))
    if col_count > 8:
        raise ValueError("Tables are limited to eight columns")
    normalized = [list(row[:col_count]) + [""] * max(0, col_count - len(row)) for row in rows]
    if widths and len(widths) == col_count:
        numeric = [float(w) for w in widths]
        if all(math.isfinite(w) and w > 0 for w in numeric):
            total = sum(numeric)
            col_widths = [CONTENT_W * w / total for w in numeric]
        else:
            raise ValueError("Table widths must be finite positive numbers")
    else:
        col_widths = [CONTENT_W / col_count] * col_count
    def owner_cell(value: Any) -> str:
        text = str(value or "")
        if not state.include_sources:
            text = re.sub(r"(?i)\bCoinGecko\s+(?:bitcoin|binancecoin|kucoin-shares)\b", "", text)
            text = re.sub(r"(?i)\b(?:CoinGecko|Frankfurter|Yahoo(?: Finance)?|Met Office)\b", "", text)
            text = re.sub(r"(?i)\b(?:API|endpoint|provider fallback|retrieval diagnostic)\b", "", text)
            text = re.sub(r"\s*[;·|]\s*(?=$|[.,])", " ", text)
            text = re.sub(r"\s{2,}", " ", text).strip(" ;·|")
        return text
    data = [[_p(owner_cell(cell), styles["th"] if ridx == 0 else styles["table"], state)
             for cell in row] for ridx, row in enumerate(normalized)]
    table = Table(data, colWidths=col_widths, repeatRows=1, hAlign="LEFT",
                  splitByRow=1, splitInRow=0)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), PANEL),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1),
         [colors.HexColor("#232323"), colors.HexColor("#1D1D1D")]),
        ("GRID", (0, 0), (-1, -1), .45, RULE),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    return table


def _markdown_blocks(markdown: str, styles: dict[str, ParagraphStyle],
                     state: RenderState) -> list[Any]:
    line_breaks = re.compile(r"\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")
    if sum(1 for _ in line_breaks.finditer(markdown)) >= MAX_MARKDOWN_LINES:
        raise ValueError("Markdown exceeds the 5,000-line safety limit")
    lines = markdown.splitlines()
    blocks: list[Any] = []
    i = 0
    hidden_source_section = False
    first_title_skipped = False
    while i < len(lines):
        raw = lines[i].rstrip()
        if SOURCES_HEADING_RE.match(raw):
            hidden_source_section = not state.include_sources
            if state.include_sources:
                blocks.append(_p(re.sub(r"^\s*#+\s*", "", raw).strip(), styles["h1"], state))
            i += 1
            continue
        if hidden_source_section:
            if raw.startswith("#") and not SOURCES_HEADING_RE.match(raw):
                hidden_source_section = False
            else:
                i += 1
                continue
        if raw.strip() and DIAGNOSTIC_LINE_RE.match(raw):
            i += 1
            continue
        if raw.startswith("# "):
            if not first_title_skipped:
                first_title_skipped = True
            else:
                blocks.append(_p(raw[2:], styles["h1"], state))
        elif raw.startswith("## "):
            blocks.append(_p(raw[3:], styles["h1"], state))
        elif raw.startswith("### "):
            blocks.append(_p(raw[4:], styles["h2"], state))
        elif raw.startswith("| ") or raw.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                row = [cell.strip() for cell in lines[i].strip().strip("|").split("|")]
                if not row or not all(re.fullmatch(r":?-{3,}:?", c) for c in row):
                    rows.append(row)
                i += 1
            blocks.append(_table(rows, styles, state))
            blocks.append(Spacer(1, 6))
            continue
        elif raw.startswith("> "):
            blocks.append(_box([_p(raw[2:], styles["body"], state)], PANEL, ACCENT))
            blocks.append(Spacer(1, 5))
        elif raw.startswith("```"):
            code_lines = []
            i += 1
            while i < len(lines) and not lines[i].startswith("```"):
                safe_code = SECRET_RE.sub("[redacted]", lines[i])
                safe_code = SENSITIVE_URL_QUERY_RE.sub(r"\1[redacted]", safe_code)
                safe_code = URL_RE.sub("[URL omitted]", safe_code)
                code_lines.append(html.escape(safe_code))
                i += 1
            code = ParagraphStyle("code", parent=styles["body"], fontName="Courier",
                                  fontSize=8, leading=11, splitLongWords=1)
            code_rows = [[Paragraph(line or "&nbsp;", code)] for line in code_lines]
            code_table = Table(code_rows, colWidths=[CONTENT_W], hAlign="LEFT",
                               splitByRow=1, splitInRow=1)
            code_table.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), BG),
                ("BOX", (0, 0), (-1, -1), .5, RULE),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 2),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
            ]))
            blocks.append(code_table)
            blocks.append(Spacer(1, 6))
        elif raw.startswith(("- ", "* ")):
            blocks.append(Paragraph(_inline(raw[2:], state), styles["bullet"], bulletText="•"))
        elif re.match(r"^\d+[.)]\s", raw):
            num, rest = re.split(r"[.)]\s", raw, maxsplit=1)
            blocks.append(Paragraph(_inline(rest, state), styles["bullet"], bulletText=num + "."))
        elif raw.strip() == "":
            previous = blocks[-1] if blocks else None
            if not (isinstance(previous, Paragraph) and previous.style.name in {"h1", "h2"}):
                blocks.append(Spacer(1, 3))
        elif raw.startswith("!PASS:"):
            blocks.append(_box([_p(raw[6:].strip(), styles["body"], state)], PASS_BG, GREEN))
            blocks.append(Spacer(1, 5))
        elif raw.startswith("!SAFE:"):
            blocks.append(_box([_p(raw[6:].strip(), styles["body"], state)], PASS_BG, GREEN))
            blocks.append(Spacer(1, 5))
        elif raw.startswith("!MED:"):
            blocks.append(_box([_p(raw[5:].strip(), styles["body"], state)], ORANGE_BG, ORANGE))
            blocks.append(Spacer(1, 5))
        elif raw.startswith("!BUG:"):
            blocks.append(_box([_p(raw[5:].strip(), styles["body"], state)], ORANGE_BG, ORANGE))
            blocks.append(Spacer(1, 5))
        elif raw.startswith("!RISK:"):
            blocks.append(_box([_p(raw[6:].strip(), styles["body"], state)], RED_BG, RED))
            blocks.append(Spacer(1, 5))
        elif raw.startswith("!DANGER:"):
            blocks.append(_box([_p(raw[8:].strip(), styles["body"], state)], RED_BG, RED))
            blocks.append(Spacer(1, 5))
        elif raw.startswith("!WARN:"):
            blocks.append(_box([_p(raw[6:].strip(), styles["body"], state)], WARN_BG, ACCENT))
            blocks.append(Spacer(1, 5))
        else:
            blocks.append(_p(raw, styles["body"], state))
        i += 1
    return blocks


def _section_blocks(section: dict[str, Any], styles: dict[str, ParagraphStyle],
                    state: RenderState) -> list[Any]:
    kind = str(section.get("type", "paragraph")).lower().replace("-", "_")
    out: list[Any] = []
    heading = str(section.get("heading", section.get("title", ""))).strip()
    if heading:
        out.append(_p(heading, styles["h1" if section.get("level") != 2 else "h2"], state))
    if kind in {"summary", "callout", "owner_attention", "warning"}:
        text = section.get("content", section.get("text", ""))
        fill, border = (WARN_BG, ACCENT) if kind in {"warning", "owner_attention"} or section.get("tone") == "warning" else (PANEL, ACCENT)
        children = []
        if section.get("label"):
            children.append(_p(section["label"], styles["label"], state))
        children.append(_p(text, styles["body"], state))
        out.append(_box(children, fill, border))
    elif kind == "paragraph":
        out.append(_p(section.get("content", section.get("text", "")), styles["body"], state))
    elif kind in {"list", "bullets", "numbered_list"}:
        items = section.get("items", [])
        for index, item in enumerate(items, 1):
            text = item.get("text", "") if isinstance(item, dict) else item
            bullet = f"{index}." if kind == "numbered_list" or section.get("ordered") else "•"
            out.append(Paragraph(_inline(text, state), styles["bullet"], bulletText=bullet))
    elif kind in {"metrics", "metric_cards"}:
        cards = section.get("items", [])
        cells = []
        for card in cards:
            card = card if isinstance(card, dict) else {"value": card}
            content = []
            if card.get("label"):
                content.append(_p(card["label"], styles["label"], state))
            if card.get("value") is not None:
                content.append(_p(card["value"], styles["metric"], state))
            if card.get("detail"):
                content.append(_p(card["detail"], styles["small"], state))
            cells.append(_box(content, PANEL, RULE, padding=7))
        per_row = max(1, min(int(section.get("columns", 2)), 4))
        grid = []
        for n in range(0, len(cells), per_row):
            row = cells[n:n + per_row]
            row += [""] * (per_row - len(row))
            grid.append(row)
        if grid:
            widths = [CONTENT_W / per_row] * per_row
            table = Table(grid, colWidths=widths, hAlign="LEFT", splitByRow=1, splitInRow=0)
            table.setStyle(TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]))
            out.append(table)
    elif kind in {"table", "risk_table", "change_log", "event_rows"}:
        columns = section.get("columns", [])
        rows = section.get("rows", section.get("items", []))
        if kind == "event_rows" and not columns:
            columns = ["Time", "Event", "Location"]
        table_rows = [columns] if columns else []
        for row in rows:
            if isinstance(row, dict):
                table_rows.append([row.get(str(c), row.get(str(c).lower(), "")) for c in columns] if columns else list(row.values()))
            else:
                table_rows.append(list(row) if isinstance(row, (tuple, list)) else [row])
        out.append(_table(table_rows, styles, state, section.get("widths")))
    elif kind in {"finding", "finding_card", "event", "event_card"}:
        items = section.get("items", [section])
        for item in items:
            if not isinstance(item, dict):
                item = {"title": str(item)}
            row = []
            title = item.get("title", item.get("name", ""))
            state_text = item.get("status", item.get("time", ""))
            if title:
                row.append(_p(title, styles["h2"], state))
            if state_text:
                row.append(_p(state_text, styles["label"], state))
            if item.get("detail", item.get("description")):
                row.append(_p(item.get("detail", item.get("description")), styles["body"], state))
            out.append(_box(row, PANEL, ACCENT if str(item.get("status", "")).upper() in {"WATCH", "RISK", "HIGH"} else RULE))
            out.append(Spacer(1, 4))
    elif kind == "markdown":
        out.extend(_markdown_blocks(str(section.get("content", "")), styles, state))
    elif kind == "page_break":
        out.append(PageBreak())
    else:
        raise ValueError(f"Unsupported report section type: {kind}")
    if out and heading and len(out) > 1:
        # Keep the heading with its first row/card; long sections can flow after that.
        out[0:2] = [KeepTogether(out[0:2])]
    return out


def _parse_date(value: Any) -> str:
    if not value:
        return date.today().strftime("%-d %b %Y")
    text = str(value)
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).strftime("%-d %b %Y")
    except ValueError:
        try:
            return date.fromisoformat(text[:10]).strftime("%-d %b %Y")
        except ValueError:
            return SECRET_RE.sub("[redacted]", text.replace("\n", " ")[:60])


def _decorate(canvas: Any, doc: Any, footer_date: str, timezone: str) -> None:
    canvas.saveState()
    canvas.setFillColor(BG)
    canvas.rect(0, 0, PAGE_W, PAGE_H, stroke=0, fill=1)
    canvas.setFillColor(ACCENT)
    canvas.rect(0, PAGE_H - 8 * mm, PAGE_W, 8 * mm, stroke=0, fill=1)
    canvas.setFillColor(BG)
    canvas.setFont("Helvetica-Bold", 7.5)
    canvas.drawString(MARGIN, PAGE_H - 5.5 * mm, "OWNER REPORT")
    canvas.setStrokeColor(RULE)
    canvas.setLineWidth(.5)
    canvas.line(MARGIN, 13 * mm, PAGE_W - MARGIN, 13 * mm)
    canvas.setFillColor(MUTED)
    canvas.setFont("Helvetica", 7.5)
    footer = f"{footer_date.replace(chr(10), ' ')[:18]}  ·  {timezone.replace(chr(10), ' ')[:32]}"
    canvas.drawString(MARGIN, 9.5 * mm, footer)
    canvas.drawRightString(PAGE_W - MARGIN, 9.5 * mm, f"Page {doc.page}")
    canvas.restoreState()


def _normalize_report(value: Any, default_title: str = "Owner Report") -> dict[str, Any]:
    if isinstance(value, dict):
        report = value
    elif isinstance(value, str):
        report = {"title": default_title, "sections": [{"type": "markdown", "content": value}]}
    else:
        raise ValueError("Report input must be a JSON object or Markdown text")
    if not isinstance(report.get("sections", []), list):
        raise ValueError("sections must be a list")
    if len(report.get("sections", [])) > 300:
        raise ValueError("Report has too many sections")
    total_items = 0
    total_text = 0
    def inspect(node: Any, depth: int = 0) -> None:
        nonlocal total_items, total_text
        if depth > MAX_NESTING_DEPTH:
            raise ValueError("Report structure is nested too deeply")
        if isinstance(node, dict):
            if len(node) > 100:
                raise ValueError("Report object has too many fields")
            total_items += len(node)
            for key, item in node.items():
                total_text += len(str(key))
                inspect(item, depth + 1)
        elif isinstance(node, list):
            if len(node) > MAX_COLLECTION_ITEMS:
                raise ValueError("Report collection exceeds the 500-item limit")
            total_items += len(node)
            for item in node:
                inspect(item, depth + 1)
        elif isinstance(node, str):
            total_text += len(node)
        if total_items > MAX_TOTAL_ITEMS or total_text > MAX_TOTAL_TEXT:
            raise ValueError("Report exceeds the structured content limits")
    inspect(report)
    try:
        serialized = json.dumps(report, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError("Report must contain only JSON-compatible values") from exc
    if len(serialized.encode("utf-8")) > MAX_REPORT_BYTES:
        raise ValueError("Report exceeds the 1 MiB safety limit")
    return report


def render_report(report: dict[str, Any] | str, output: str | Path,
                  include_sources: bool = False) -> Path:
    """Render a normalized report or Markdown string to an owner-facing PDF."""
    report = _normalize_report(report)
    out_path = Path(output)
    if out_path.suffix.lower() != ".pdf":
        raise ValueError("Output filename must end in .pdf")
    if not out_path.parent.exists() or not out_path.parent.is_dir():
        raise ValueError("Output directory must already exist")
    state = RenderState(include_sources=bool(include_sources))
    styles = _styles()
    story: list[Any] = []
    title = str(report.get("title") or "Owner Report")[:220]
    story.append(_p(title, styles["title"], state))
    meta = report.get("metadata") if isinstance(report.get("metadata"), dict) else {}
    subtitle_parts = []
    if report.get("subtitle"):
        subtitle_parts.append(str(report["subtitle"]))
    for key in ("date", "local_time", "report_type", "context"):
        value = meta.get(key, report.get(key))
        if value:
            subtitle_parts.append(str(value))
    if subtitle_parts:
        story.append(_p("  ·  ".join(subtitle_parts), styles["subtitle"], state))
    sections = report.get("sections") or []
    if not sections and report.get("content"):
        story.extend(_markdown_blocks(str(report["content"]), styles, state))
    for section in sections:
        if not isinstance(section, dict):
            raise ValueError("Each section must be an object")
        story.extend(_section_blocks(section, styles, state))
        story.append(Spacer(1, 3))
    if state.include_sources and state.sources:
        story.append(PageBreak())
        story.append(_p("References", styles["h1"], state))
        for index, (label, url) in enumerate(state.sources, 1):
            safe_url = html.escape(url, quote=True)
            safe_label = html.escape(label, quote=False)
            story.append(Paragraph(f'{index}. <link href="{safe_url}" color="#FFB000">{safe_label}</link>', styles["small"]))
    footer_date = _parse_date(meta.get("date", report.get("date")))
    timezone = SECRET_RE.sub("[redacted]", str(meta.get("timezone", report.get("timezone", "Europe/London"))))
    doc = BaseDocTemplate(str(out_path), pagesize=A4, leftMargin=MARGIN,
                          rightMargin=MARGIN, topMargin=17 * mm, bottomMargin=18 * mm,
                          title=title, author="Charcoal Amber V2")
    frame = Frame(MARGIN, 18 * mm, CONTENT_W, PAGE_H - 17 * mm - 18 * mm,
                  id="content", leftPadding=0, rightPadding=0,
                  topPadding=0, bottomPadding=0)
    doc.addPageTemplates([PageTemplate(
        id="owner-report", frames=[frame],
        onPage=lambda c, d: _decorate(c, d, footer_date, timezone),
    )])
    doc.build(story)
    return out_path


def render_file(input_path: str | Path, output_path: str | Path,
                include_sources: bool = False) -> Path:
    source = Path(input_path)
    if not source.is_file():
        raise ValueError("Input report file does not exist")
    if source.stat().st_size > MAX_INPUT_BYTES:
        raise ValueError("Input report exceeds the 2 MiB safety limit")
    raw = source.read_text(encoding="utf-8")
    if source.suffix.lower() == ".json":
        parsed = json.loads(raw)
        report = _normalize_report(parsed, source.stem.replace("-", " ").title())
    else:
        first_line = next((line.strip() for line in raw.splitlines() if line.strip()), "")
        title = first_line[2:].strip() if first_line.startswith("# ") else source.stem.replace("-", " ").title()
        report = {"title": title,
                  "sections": [{"type": "markdown", "content": raw}]}
    return render_report(report, output_path, include_sources=include_sources)


def main(argv: list[str] | None = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description="Render Charcoal Amber V2 owner reports")
    parser.add_argument("input", help="UTF-8 Markdown or normalized JSON report")
    parser.add_argument("output", help="Output PDF path")
    parser.add_argument("--include-sources", action="store_true",
                        help="Add sanitized source links in a references appendix")
    args = parser.parse_args(argv)
    try:
        result = render_file(args.input, args.output, args.include_sources)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"Render failed: {exc}", file=sys.stderr)
        return 2
    print(f"Created: {result}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
