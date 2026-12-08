"""Lay printable blocks out on A4 pages with ReportLab."""

from __future__ import annotations

import datetime as _dt
import io
import logging
from html import escape
from pathlib import Path

from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import (
    BaseDocTemplate,
    CondPageBreak,
    Flowable,
    Frame,
    FrameBreak,
    HRFlowable,
    Image,
    KeepTogether,
    NextPageTemplate,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)
from reportlab.platypus.doctemplate import LayoutError
from reportlab.platypus.tableofcontents import TableOfContents

from .. import APP_NAME, __version__
from ..options import JobOptions
from .fonts import FontSet
from .ir import Block, Code, DocMeta, Figure, Formula, Heading, ListEntry, PageBreakMark, Para, TableBlock
from .rtl import BidiParagraph, base_direction, has_rtl, shape, visual

log = logging.getLogger("ocrify.a4")

INK = colors.HexColor("#1b1f24")
MUTED = colors.HexColor("#5b6470")
RULE = colors.HexColor("#c9ced6")
ACCENT = colors.HexColor("#1f4e8c")
TABLE_HEAD = colors.HexColor("#e6ebf1")
TABLE_GRID = colors.HexColor("#b7bec8")
ZEBRA = colors.HexColor("#f6f7f9")
CODE_BG = colors.HexColor("#f2f3f5")
NOTE_BG = colors.HexColor("#edf2f8")

PAGE_W, PAGE_H = A4

try:  # optional: hyphenation dictionaries for nicer justified text
    import pyphen  # noqa: F401
    _HYPHENATION = True
except ImportError:  # pragma: no cover
    _HYPHENATION = False
MARGINS = {"narrow": 12 * mm, "normal": 18 * mm, "wide": 25 * mm}
HEADER_SPACE = 7 * mm   # room for running header / footer inside the margins
COLUMN_GAP = 7 * mm


# ---------------------------------------------------------------------------
# Page furniture
# ---------------------------------------------------------------------------

def _canvas_class(meta: DocMeta, fonts: FontSet, margin: float, label: str):
    """A canvas that knows the total page count when drawing headers/footers."""

    def fit(text: str, font: str, size: float, width: float) -> str:
        if stringWidth(text, font, size) <= width:
            return text
        while text and stringWidth(text + "…", font, size) > width:
            text = text[:-1]
        return text + "…"

    def draw_text(c, x, y, text, size, align="left", width=None):
        fam = fonts.family_for(text)
        text = fonts.safe_text(text, fam)
        if width:
            text = fit(text, fam.regular, size, width)
        if has_rtl(text):
            text = visual(shape(text), base_direction(text) == "rtl")
        c.setFont(fam.regular, size)
        {"left": c.drawString, "right": c.drawRightString, "center": c.drawCentredString}[align](x, y, text)

    class NumberedCanvas(rl_canvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._page_states = []

        def showPage(self):
            self._page_states.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._page_states)
            for state in self._page_states:
                self.__dict__.update(state)
                self._furniture(total)
                super().showPage()
            super().save()

        def _furniture(self, total: int) -> None:
            page = self._pageNumber
            self.saveState()
            self.setFillColor(MUTED)
            self.setStrokeColor(RULE)
            self.setLineWidth(0.4)
            usable = PAGE_W - 2 * margin
            if page > 1:
                y = PAGE_H - margin
                draw_text(self, margin, y, meta.title, 7.5, width=usable * 0.7)
                if label:
                    draw_text(self, PAGE_W - margin, y, label, 7.5, align="right")
                self.line(margin, y - 2.2 * mm, PAGE_W - margin, y - 2.2 * mm)
            y = margin - 4 * mm
            self.line(margin, y + 4.2 * mm, PAGE_W - margin, y + 4.2 * mm)
            if meta.source_name:
                draw_text(self, margin, y, meta.source_name, 7.5, width=usable * 0.6)
            draw_text(self, PAGE_W - margin, y, f"Page {page} of {total}", 7.5, align="right")
            self.restoreState()

    return NumberedCanvas


class _Doc(BaseDocTemplate):
    def __init__(self, filename: str, margin: float, columns: int, title_height: float, **kw):
        super().__init__(filename, pagesize=A4, leftMargin=margin, rightMargin=margin,
                         topMargin=margin + HEADER_SPACE, bottomMargin=margin + HEADER_SPACE, **kw)
        x, y = self.leftMargin, self.bottomMargin
        w, h = self.width, self.height
        if columns == 2:
            cw = (w - COLUMN_GAP) / 2
            main = [Frame(x, y, cw, h, id="c1", leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0),
                    Frame(x + cw + COLUMN_GAP, y, cw, h, id="c2", leftPadding=0, rightPadding=0,
                          topPadding=0, bottomPadding=0)]
            th = min(title_height, h * 0.6)
            first = [Frame(x, y + h - th, w, th, id="title", leftPadding=0, rightPadding=0,
                           topPadding=0, bottomPadding=0),
                     Frame(x, y, cw, h - th, id="f1", leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0),
                     Frame(x + cw + COLUMN_GAP, y, cw, h - th, id="f2", leftPadding=0, rightPadding=0,
                           topPadding=0, bottomPadding=0)]
            self.addPageTemplates([PageTemplate("first", first), PageTemplate("main", main)])
            self.column_width = cw
        else:
            frame = Frame(x, y, w, h, id="body", leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
            self.addPageTemplates([PageTemplate("main", [frame])])
            self.column_width = w
        self._outline_level = -1

    def beforeDocument(self):
        self._outline_level = -1

    def afterFlowable(self, flowable):
        info = getattr(flowable, "_ocr_heading", None)
        if not info:
            return
        level, text, key = info
        level = max(0, min(level, self._outline_level + 1))  # outlines can't skip levels
        self._outline_level = level
        self.canv.bookmarkPage(key)
        self.canv.addOutlineEntry(text[:120], key, level=level, closed=level >= 1)
        if level <= 1:
            shown = text
            if has_rtl(shown):  # the TOC draws plain left-to-right text: pre-shape it
                shown = visual(shape(shown), base_direction(shown) == "rtl")
            self.notify("TOCEntry", (level, escape(shown, quote=False), self.page, key))


# ---------------------------------------------------------------------------
# Story building
# ---------------------------------------------------------------------------

class _StoryBuilder:
    def __init__(self, fonts: FontSet, opts: JobOptions, width: float, frame_height: float,
                 safe: bool = False) -> None:
        self.fonts, self.opts, self.width, self.safe = fonts, opts, width, safe
        self.frame_height = frame_height
        self.base = opts.font_size
        self._key = 0
        b = self.base
        body = fonts.body.name
        head = fonts.heading.name
        # Justified narrow columns need hyphenation to avoid rivers of white space.
        justify = opts.justify and (opts.columns == 1 or _HYPHENATION)
        hyph = {"hyphenationLang": "en_US", "embeddedHyphenation": 0} if _HYPHENATION and justify else {}
        self.styles = {
            "body": ParagraphStyle("body", fontName=body, fontSize=b, leading=b * 1.38, textColor=INK,
                                   alignment=TA_JUSTIFY if justify else TA_LEFT,
                                   spaceAfter=b * 0.55, allowWidows=0, allowOrphans=0, **hyph),
            "title": ParagraphStyle("title", fontName=head, fontSize=b * 2.0, leading=b * 2.45,
                                    textColor=INK, spaceAfter=b * 0.35),
            "h1": ParagraphStyle("h1", fontName=head, fontSize=b * 1.5, leading=b * 1.9, textColor=INK,
                                 spaceBefore=b * 1.15, spaceAfter=b * 0.45, keepWithNext=1),
            "h2": ParagraphStyle("h2", fontName=head, fontSize=b * 1.25, leading=b * 1.6, textColor=INK,
                                 spaceBefore=b * 0.95, spaceAfter=b * 0.35, keepWithNext=1),
            "h3": ParagraphStyle("h3", fontName=head, fontSize=b * 1.08, leading=b * 1.4,
                                 textColor=colors.HexColor("#2c3440"), spaceBefore=b * 0.8,
                                 spaceAfter=b * 0.3, keepWithNext=1),
            "meta": ParagraphStyle("meta", fontName=body, fontSize=b * 0.82, leading=b * 1.15, textColor=MUTED),
            "caption": ParagraphStyle("caption", fontName=body, fontSize=b * 0.86, leading=b * 1.15,
                                      textColor=MUTED, alignment=TA_CENTER, spaceBefore=2, spaceAfter=b * 0.8),
            "small": ParagraphStyle("small", fontName=body, fontSize=b * 0.84, leading=b * 1.15,
                                    textColor=colors.HexColor("#3a414b"), spaceAfter=b * 0.35),
            "note": ParagraphStyle("note", fontName=body, fontSize=b * 0.88, leading=b * 1.25, textColor=INK,
                                   backColor=NOTE_BG, borderPadding=(5, 7, 5, 7), spaceBefore=4,
                                   spaceAfter=b * 1.1),
            "code": ParagraphStyle("code", fontName=fonts.mono.name, fontSize=b * 0.8, leading=b * 1.08,
                                   textColor=INK, backColor=CODE_BG, borderPadding=(4, 5, 4, 5),
                                   spaceBefore=4, spaceAfter=b * 0.9, alignment=TA_LEFT),
            "formula": ParagraphStyle("formula", fontName=fonts.mono.name, fontSize=b * 0.85,
                                      leading=b * 1.15, textColor=INK, alignment=TA_CENTER,
                                      spaceBefore=3, spaceAfter=b * 0.7),
            "cell": ParagraphStyle("cell", fontName=body, fontSize=b * 0.85, leading=b * 1.08, textColor=INK),
        }
        self.styles["cell_head"] = ParagraphStyle("cell_head", parent=self.styles["cell"],
                                                  fontName=fonts.body.bold)

    # -- text ---------------------------------------------------------------------
    def para(self, text: str, markup: str | None, style: ParagraphStyle, *, bold: bool = False,
             italic: bool = False) -> Flowable:
        preferred = self.fonts.heading if style.name in ("title", "h1", "h2", "h3") else self.fonts.body
        if style.name in ("code", "formula"):
            preferred = self.fonts.mono
        fam = self.fonts.family_for(text, preferred)
        if has_rtl(text):
            font = fam.bold if bold else (fam.italic if italic else fam.regular)
            align = "center" if style.alignment == TA_CENTER else None
            return BidiParagraph(text, font, style.fontSize, style.leading, align=align,
                                 color=style.textColor, space_before=style.spaceBefore,
                                 space_after=style.spaceAfter, back_color=style.backColor)
        if fam is not preferred or fam.builtin:
            style = ParagraphStyle(f"{style.name}-fb", parent=style, fontName=fam.name)
        if fam.builtin or markup is None:
            markup = escape(self.fonts.safe_text(text, fam), quote=False)
        if bold:
            markup = f"<b>{markup}</b>"
        if italic:
            markup = f"<i>{markup}</i>"
        try:
            return Paragraph(markup, style)
        except Exception:  # malformed markup: fall back to plain text
            return Paragraph(escape(self.fonts.safe_text(text, fam), quote=False), style)

    def heading(self, text: str, level: int, *, outline: bool = True) -> Flowable:
        style = self.styles["h1" if level <= 1 else "h2" if level == 2 else "h3"]
        flow = self.para(text, escape(text, quote=False), style, bold=True)
        flow.keepWithNext = 1
        if outline:
            self._key += 1
            flow._ocr_heading = (max(0, level - 1), text, f"h{self._key}")
        return flow

    def list_entry(self, e: ListEntry) -> Flowable:
        b = self.base
        indent = b * 1.5 * (e.level + 1)
        fam = self.fonts.family_for(e.text + e.marker)
        if has_rtl(e.text):
            return BidiParagraph(e.text, fam.regular, b, b * 1.36, indent=indent, bullet=e.marker,
                                 color=INK, space_after=b * 0.25)
        style = ParagraphStyle(f"li{e.level}", parent=self.styles["body"], fontName=fam.name,
                               alignment=TA_LEFT, leftIndent=indent, bulletIndent=indent - b * 1.35,
                               bulletFontName=fam.regular, spaceAfter=b * 0.25)
        markup = e.markup if not fam.builtin else escape(self.fonts.safe_text(e.text, fam), quote=False)
        marker = escape(self.fonts.safe_text(e.marker, fam), quote=False)
        try:
            return Paragraph(markup, style, bulletText=marker)
        except Exception:
            return Paragraph(escape(self.fonts.safe_text(e.text, fam), quote=False), style, bulletText=marker)

    def code(self, c: Code) -> Flowable:
        fam = self.fonts.family_for(c.text, self.fonts.mono)
        lines = []
        for line in self.fonts.safe_text(c.text, fam).split("\n"):
            stripped = line.lstrip(" ")
            lines.append("&nbsp;" * (len(line) - len(stripped)) + escape(stripped, quote=False))
        style = self.styles["code"]
        if fam is not self.fonts.mono:
            style = ParagraphStyle("code-fb", parent=style, fontName=fam.name)
        return Paragraph("<br/>".join(lines), style)

    # -- images -----------------------------------------------------------------
    def image(self, img: PILImage.Image, dpi: float, max_w: float, max_h: float) -> Flowable | None:
        try:
            img = _flatten(img)
            if self.opts.grayscale_images and img.mode != "L":
                img = img.convert("L")
            dpi = dpi if dpi and dpi > 20 else 144.0
            w = min(max_w, img.width / dpi * 72.0)
            h = w * img.height / img.width
            if h > max_h:
                h = max_h
                w = h * img.width / img.height
            if w < 4 or h < 4:
                return None
            target = int(w / 72.0 * 220)  # ~220 dpi at print size keeps PDFs small
            if img.width > target * 1.25 and target > 32:
                img = img.resize((target, max(1, round(img.height * target / img.width))),
                                 PILImage.LANCZOS)
            buf = io.BytesIO()
            if _photo_like(img):
                img.save(buf, "JPEG", quality=85, optimize=True)
            else:
                img.save(buf, "PNG", optimize=True)
            buf.seek(0)
            flow = Image(buf, width=w, height=h)
            flow.hAlign = "CENTER"
            return flow
        except Exception as exc:
            log.warning("Skipping an image that could not be encoded: %s", exc)
            return None

    def figure(self, f: Figure) -> list[Flowable]:
        max_h = self.frame_height * (0.42 if self.safe else 0.62)
        out: list[Flowable] = []
        flow = self.image(f.image, f.dpi, self.width, max_h)
        if flow is None:
            return out
        out.append(Spacer(1, 3))
        out.append(flow)
        if f.caption:
            out.append(self.para(f.caption, escape(f.caption, quote=False), self.styles["caption"], italic=True))
        else:
            out.append(Spacer(1, self.base * 0.7))
        if f.description:
            out.append(self.para("Description: " + f.description, None, self.styles["small"]))
        return [KeepTogether(out)]

    def formula(self, f: Formula) -> list[Flowable]:
        if f.image is not None:
            flow = self.image(f.image, f.dpi, self.width, self.frame_height * 0.3)
            if flow is not None:
                return [Spacer(1, 2), flow, Spacer(1, self.base * 0.6)]
        if f.latex:
            return [self.para(f.latex, None, self.styles["formula"], italic=True)]
        return []

    # -- tables -----------------------------------------------------------------
    def table(self, t: TableBlock) -> list[Flowable]:
        out: list[Flowable] = []
        if t.caption:
            cap = self.para(t.caption, escape(t.caption, quote=False), self.styles["caption"], italic=True)
            cap.keepWithNext = 1
            out.append(cap)
        if self.safe:
            for row in t.grid:
                line = " | ".join(cell for cell in row if cell)
                if line:
                    out.append(self.para(line, None, self.styles["small"]))
            out.append(Spacer(1, self.base * 0.6))
            return out

        nrows, ncols = len(t.grid), len(t.grid[0]) if t.grid else 0
        if not nrows or not ncols:
            return out
        scale = 1.0 if ncols <= 4 else 0.92 if ncols <= 7 else 0.8 if ncols <= 11 else 0.7
        size = max(6.0, self.base * 0.85 * scale)
        cell = ParagraphStyle("cellx", parent=self.styles["cell"], fontSize=size, leading=size * 1.22)
        head = ParagraphStyle("cellh", parent=cell, fontName=self.fonts.body.bold)

        covered = set()
        for c0, r0, c1, r1 in t.spans:
            for r in range(r0, r1 + 1):
                for c in range(c0, c1 + 1):
                    if (r, c) != (r0, c0):
                        covered.add((r, c))

        data = []
        for r, row in enumerate(t.grid):
            cells = []
            for c, text in enumerate(row):
                if (r, c) in covered or not text:
                    cells.append("")
                    continue
                style = head if r < t.header_rows else cell
                fam = self.fonts.family_for(text)
                if has_rtl(text):
                    cells.append(BidiParagraph(text, fam.bold if r < t.header_rows else fam.regular,
                                               size, size * 1.22))
                else:
                    if fam is not self.fonts.body or fam.builtin:
                        style = ParagraphStyle("cellfb", parent=style,
                                               fontName=fam.bold if r < t.header_rows else fam.regular)
                    cells.append(Paragraph(escape(self.fonts.safe_text(text, fam), quote=False), style))
            data.append(cells)

        widths = _column_widths(t.grid, covered, self.width, size * 2.5, cell.fontName,
                                head.fontName, size, t.header_rows)
        cmds = [
            ("GRID", (0, 0), (-1, -1), 0.4, TABLE_GRID),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 3),
            ("RIGHTPADDING", (0, 0), (-1, -1), 3),
            ("TOPPADDING", (0, 0), (-1, -1), 2),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
        ]
        if t.header_rows:
            cmds.append(("BACKGROUND", (0, 0), (-1, t.header_rows - 1), TABLE_HEAD))
        if nrows - t.header_rows > 3:
            cmds.append(("ROWBACKGROUNDS", (0, t.header_rows), (-1, -1), [colors.white, ZEBRA]))
        repeat = t.header_rows if 0 < t.header_rows < nrows else 0
        for c0, r0, c1, r1 in t.spans:
            cmds.append(("SPAN", (c0, r0), (c1, r1)))
            if repeat and r0 < repeat <= r1:
                repeat = 0  # a span crossing the header boundary can't be repeated
        has_vertical_spans = any(r1 > r0 for _c0, r0, _c1, r1 in t.spans)
        table = Table(data, colWidths=widths, repeatRows=repeat,
                      splitInRow=0 if has_vertical_spans else 1, hAlign="LEFT")
        table.setStyle(TableStyle(cmds))
        out.append(table)
        out.append(Spacer(1, self.base * 0.9))
        return out

    # -- whole story ----------------------------------------------------------------
    def title_block(self, meta: DocMeta, summary_note: str | None) -> list[Flowable]:
        out: list[Flowable] = [self.para(meta.title, escape(meta.title, quote=False),
                                         self.styles["title"], bold=True)]
        parts = []
        if meta.source_name:
            parts.append(meta.source_name)
        if meta.pages_converted:
            first, last = meta.pages_converted[0], meta.pages_converted[-1]
            count = len(meta.pages_converted)
            pages = f"{count} page{'s' if count != 1 else ''}"
            if meta.total_pages and count < meta.total_pages:
                pages += f" (pages {first}–{last} of {meta.total_pages})"
            parts.append(pages)
        if meta.engine_label:
            parts.append(meta.engine_label)
        parts.append(_dt.date.today().strftime("%d %b %Y"))
        line = "  ·  ".join(parts)
        out.append(self.para(line, escape(line, quote=False), self.styles["meta"]))
        out.append(HRFlowable(width="100%", thickness=0.6, color=RULE, spaceBefore=6,
                              spaceAfter=self.base * 0.9))
        if summary_note:
            out.append(self.para(summary_note, None, self.styles["note"]))
        return out

    def toc(self) -> list[Flowable]:
        b = self.base
        toc = TableOfContents(dotsMinLevel=0)
        toc.levelStyles = [
            ParagraphStyle("toc0", fontName=self.fonts.body.bold, fontSize=b * 0.95, leading=b * 1.35,
                           leftIndent=0, firstLineIndent=0, spaceBefore=3, textColor=INK),
            ParagraphStyle("toc1", fontName=self.fonts.body.name, fontSize=b * 0.9, leading=b * 1.25,
                           leftIndent=b * 1.4, firstLineIndent=0, textColor=colors.HexColor("#2c3440")),
        ]
        return [self.heading("Contents", 1, outline=False), toc, Spacer(1, b), CondPageBreak(self.frame_height * 0.25)]

    def blocks(self, blocks: list[Block], title: str) -> list[Flowable]:
        story: list[Flowable] = []
        skipped_title = False
        for blk in blocks:
            if isinstance(blk, Heading):
                if blk.level == 0 and not skipped_title and blk.text == title:
                    skipped_title = True  # already printed in the title block
                    continue
                story.append(self.heading(blk.text, max(1, blk.level)))
            elif isinstance(blk, Para):
                style = {"caption": "caption", "footnote": "small", "reference": "small",
                         "note": "note"}.get(blk.kind, "body")
                story.append(self.para(blk.text, blk.markup, self.styles[style],
                                       italic=blk.kind == "caption"))
            elif isinstance(blk, ListEntry):
                story.append(self.list_entry(blk))
            elif isinstance(blk, TableBlock):
                story.extend(self.table(blk))
            elif isinstance(blk, Figure):
                story.extend(self.figure(blk))
            elif isinstance(blk, Formula):
                story.extend(self.formula(blk))
            elif isinstance(blk, Code):
                story.append(self.code(blk))
            elif isinstance(blk, PageBreakMark):
                if story and not isinstance(story[-1], PageBreak):
                    story.append(PageBreak())
        return story


def _flatten(img: PILImage.Image) -> PILImage.Image:
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = PILImage.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    if img.mode not in ("RGB", "L"):
        return img.convert("RGB")
    return img


def _photo_like(img: PILImage.Image) -> bool:
    thumb = img.copy()
    thumb.thumbnail((96, 96))
    return thumb.getcolors(maxcolors=600) is None


def _column_widths(grid, covered, total: float, min_col: float, font: str, bold: str,
                   size: float, header_rows: int) -> list[float]:
    """Share the width by content length, but never narrower than the longest word."""
    ncols = len(grid[0])
    pad = 7.0
    weights, floors = [], []
    for c in range(ncols):
        lens, floor = [], min_col
        for r in range(len(grid)):
            text = grid[r][c]
            if (r, c) in covered or not text:
                continue
            lens.append(len(text))
            # a cell spanning several columns doesn't force this column wide
            spans_more = (r, c + 1) in covered
            if not spans_more:
                longest = max(text.split(), key=len, default="")
                floor = max(floor, stringWidth(longest, bold if r < header_rows else font, size) + pad)
        weights.append(max(3.0, min(45.0, 0.6 * max(lens) + 0.4 * sum(lens) / len(lens))) if lens else 3.0)
        floors.append(min(floor, total * 0.45))
    if sum(floors) >= total:  # too many columns: equal shares
        return [total / ncols] * ncols
    weights = [w ** 0.8 for w in weights]  # damp very long columns
    widths = [total * w / sum(weights) for w in weights]
    for _ in range(4):  # lift columns to their floor, taking space from the others
        short = [i for i in range(ncols) if widths[i] < floors[i] - 0.01]
        if not short:
            break
        need = sum(floors[i] - widths[i] for i in short)
        for i in short:
            widths[i] = floors[i]
        donors = [i for i in range(ncols) if i not in short and widths[i] > floors[i]]
        spare = sum(widths[i] - floors[i] for i in donors)
        if spare <= 0:
            break
        for i in donors:
            widths[i] -= need * (widths[i] - floors[i]) / spare
    scale = total / sum(widths)
    return [w * scale for w in widths]


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def render_pdf(blocks: list[Block], meta: DocMeta, opts: JobOptions, out_path: Path, *,
               summary_note: str | None = None, label: str = "") -> int:
    """Write the A4 PDF and return its page count."""
    fonts = FontSet(opts.font_style)
    margin = MARGINS.get(opts.margins, MARGINS["normal"])
    frame_w_full = PAGE_W - 2 * margin
    frame_h = PAGE_H - 2 * (margin + HEADER_SPACE)
    columns = opts.columns
    col_w = (frame_w_full - COLUMN_GAP) / 2 if columns == 2 else frame_w_full
    headings = sum(1 for b in blocks if isinstance(b, Heading) and b.level >= 1)
    want_toc = opts.toc and headings >= 3 and summary_note is None
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    last_error: Exception | None = None
    for safe in (False, True):
        sb = _StoryBuilder(fonts, opts, col_w, frame_h, safe=safe)
        head = _StoryBuilder(fonts, opts, frame_w_full, frame_h).title_block(meta, summary_note)
        title_h = sum(f.wrap(frame_w_full, frame_h)[1] + f.getSpaceBefore() + f.getSpaceAfter()
                      for f in head) + 6
        story: list[Flowable] = []
        if columns == 2:
            story += [NextPageTemplate("main"), *head, FrameBreak()]
        else:
            story += head
        if want_toc:
            story += sb.toc()
        content = sb.blocks(blocks, meta.title)
        if not content:
            content = [Paragraph("(No text content was found.)", sb.styles["body"])]
        story += content

        doc = _Doc(str(out_path), margin, columns, title_h,
                   title=meta.title, author=APP_NAME, creator=f"{APP_NAME} {__version__}",
                   subject=f"Printable A4 version of {meta.source_name}".strip())
        canvasmaker = _canvas_class(meta, fonts, margin, label)
        try:
            if want_toc:
                doc.multiBuild(story, canvasmaker=canvasmaker, maxPasses=6)
            else:
                doc.build(story, canvasmaker=canvasmaker)
            return _count_pages(out_path)
        except LayoutError as exc:
            last_error = exc
            log.warning("Layout problem (%s); retrying in safe mode", exc)
    raise RuntimeError(f"Could not lay out the document: {last_error}")


def _count_pages(path: Path) -> int:
    try:
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(str(path))
        try:
            return len(pdf)
        finally:
            pdf.close()
    except Exception:
        return 0
