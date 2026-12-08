"""Turn a DoclingDocument into a flat list of printable blocks.

The renderer and the summarizer both work on these blocks, so neither has to
know about Docling's tree of groups, references and provenance.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from html import escape

from docling_core.types.doc import DocItemLabel, DoclingDocument, GroupLabel
from docling_core.types.doc.document import (
    CodeItem,
    DocItem,
    FormulaItem,
    GroupItem,
    KeyValueItem,
    ListItem,
    PictureItem,
    SectionHeaderItem,
    TableItem,
    TextItem,
    TitleItem,
)
from PIL import Image

from .source_pages import SourcePages

try:  # FormItem doesn't exist in every docling-core version
    from docling_core.types.doc.document import FormItem
except ImportError:  # pragma: no cover
    FormItem = KeyValueItem

log = logging.getLogger("ocrify.ir")


# ---------------------------------------------------------------------------
# Blocks
# ---------------------------------------------------------------------------

@dataclass(kw_only=True)
class Block:
    page: int | None = None


@dataclass(kw_only=True)
class Heading(Block):
    text: str
    level: int  # 0 = document title, 1..3 = section levels


@dataclass(kw_only=True)
class Para(Block):
    text: str            # plain text (summaries, RTL rendering)
    markup: str          # ReportLab mini-HTML with bold/italic/links
    kind: str = "body"   # body | caption | footnote | reference | note


@dataclass(kw_only=True)
class ListEntry(Block):
    text: str
    markup: str
    level: int = 0
    marker: str = "•"


@dataclass(kw_only=True)
class TableBlock(Block):
    grid: list[list[str]]
    header_rows: int = 0
    spans: list[tuple[int, int, int, int]] = field(default_factory=list)  # (c0, r0, c1, r1)
    caption: str = ""


@dataclass(kw_only=True)
class Figure(Block):
    image: Image.Image
    caption: str = ""
    description: str = ""
    dpi: float = 144.0


@dataclass(kw_only=True)
class Code(Block):
    text: str
    language: str = ""


@dataclass(kw_only=True)
class Formula(Block):
    latex: str
    image: Image.Image | None = None
    dpi: float = 200.0


@dataclass(kw_only=True)
class PageBreakMark(Block):
    pass


@dataclass
class DocMeta:
    title: str
    source_name: str = ""
    total_pages: int = 0
    pages_converted: list[int] = field(default_factory=list)
    engine_label: str = ""


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f￾￿]")


def clean(text: str | None) -> str:
    return " ".join(_CTRL.sub("", text or "").split())


def clean_block(text: str | None) -> str:
    """Like clean() but keeps line breaks and indentation (code)."""
    lines = _CTRL.sub("", (text or "").replace("\t", "    ")).splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    while lines and not lines[0].strip():
        lines.pop(0)
    return "\n".join(line.rstrip() for line in lines)


def _markup(item) -> str:
    text = escape(clean(getattr(item, "text", "")), quote=False)
    if not text:
        return ""
    fmt = getattr(item, "formatting", None)
    if fmt is not None:
        if getattr(fmt, "bold", False):
            text = f"<b>{text}</b>"
        if getattr(fmt, "italic", False):
            text = f"<i>{text}</i>"
        if getattr(fmt, "underline", False):
            text = f"<u>{text}</u>"
        if getattr(fmt, "strikethrough", False):
            text = f"<strike>{text}</strike>"
        script = str(getattr(getattr(fmt, "script", None), "value", "") or "")
        if script == "sub":
            text = f"<sub>{text}</sub>"
        elif script == "super":
            text = f"<super>{text}</super>"
    link = getattr(item, "hyperlink", None)
    if link:
        href = str(link)
        if href.startswith(("http://", "https://", "mailto:")):
            text = f'<a href="{escape(href, quote=True)}" color="#1f4e8c">{text}</a>'
    return text


def _norm_marker(marker: str | None, enumerated: bool, index: int) -> str:
    m = clean(marker)
    if m in ("", "-", "*", "–", "▪", "●", "◦", "∙", "·", "o"):
        return f"{index}." if enumerated else "•"
    return m


# ---------------------------------------------------------------------------
# Builder
# ---------------------------------------------------------------------------

class IRBuilder:
    def __init__(self, doc: DoclingDocument, source: SourcePages | None = None, *,
                 include_images: bool = True, include_tables: bool = True,
                 keep_page_breaks: bool = False) -> None:
        self.doc = doc
        self.source = source
        self.include_images = include_images
        self.include_tables = include_tables
        self.keep_page_breaks = keep_page_breaks
        self.blocks: list[Block] = []
        self.title: str | None = None
        self._consumed: set[str] = set()
        self._last_page: int | None = None

    # -- entry point ---------------------------------------------------------
    def build(self) -> list[Block]:
        # Captions/footnotes of tables, figures and code can also sit in the body
        # tree; they are printed with their owner, so skip the loose copies.
        for owner in [*self.doc.tables, *self.doc.pictures, *self.doc.texts]:
            self._consume_refs(owner)
        for ref in self.doc.body.children:
            self._visit(ref.resolve(self.doc), depth=0)
        return self.blocks

    # -- helpers ---------------------------------------------------------------
    @staticmethod
    def _page_of(item) -> int | None:
        prov = getattr(item, "prov", None)
        return prov[0].page_no if prov else None

    def _emit(self, block: Block) -> None:
        if self.keep_page_breaks and block.page:
            if self._last_page is not None and block.page > self._last_page:
                self.blocks.append(PageBreakMark(page=block.page))
        if block.page:
            self._last_page = max(self._last_page or 0, block.page)
        self.blocks.append(block)

    def _consume_refs(self, item) -> None:
        for attr in ("captions", "footnotes", "references"):
            for ref in getattr(item, attr, None) or []:
                self._consumed.add(ref.cref)

    def _caption(self, item) -> str:
        try:
            return clean(item.caption_text(self.doc))
        except Exception:
            return ""

    def _crop(self, item):
        """Crop an item's region from the source page; (image, dpi) or (None, 0)."""
        if self.source is None or not getattr(item, "prov", None):
            return None, 0.0
        prov = item.prov[0]
        page = self.doc.pages.get(prov.page_no)
        if page is None or page.size is None:
            return None, 0.0
        img = self.source.crop(prov.page_no, prov.bbox, page.size.width, page.size.height)
        if img is None:
            return None, 0.0
        return img, float(img.info.get("dpi", (144.0,))[0] or 144.0)

    # -- tree walk ---------------------------------------------------------------
    def _visit(self, item, depth: int) -> None:
        ref = getattr(item, "self_ref", None)
        if ref in self._consumed:
            return
        content_layer = str(getattr(getattr(item, "content_layer", None), "value", "body"))
        if content_layer not in ("body", ""):
            return  # page headers/footers, background, notes

        if isinstance(item, GroupItem):
            if item.label == GroupLabel.INLINE:
                text, markup = self._inline(item)
                if text:
                    self._emit(Para(text=text, markup=markup, page=self._first_page(item)))
                return
            is_list = item.label in (GroupLabel.LIST, GroupLabel.ORDERED_LIST)
            counter = 0
            for child_ref in item.children:
                child = child_ref.resolve(self.doc)
                if is_list and isinstance(child, ListItem):
                    counter += 1
                    self._list_item(child, depth, counter)
                else:
                    self._visit(child, depth)
            return

        if isinstance(item, ListItem):  # list item outside a list group
            self._list_item(item, depth, 1)
        elif isinstance(item, TitleItem):
            text = clean(item.text)
            if text:
                if self.title is None:
                    self.title = text
                self._emit(Heading(text=text, level=0, page=self._page_of(item)))
        elif isinstance(item, SectionHeaderItem):
            text = clean(item.text)
            if text:
                self._emit(Heading(text=text, level=max(1, min(3, int(item.level or 1))),
                                   page=self._page_of(item)))
        elif isinstance(item, CodeItem):
            self._consume_refs(item)
            text = clean_block(item.text)
            if text:
                lang = str(getattr(getattr(item, "code_language", None), "value", "") or "")
                self._emit(Code(text=text, language="" if lang.lower() == "unknown" else lang,
                                page=self._page_of(item)))
        elif isinstance(item, FormulaItem):
            img, dpi = self._crop(item)
            latex = clean(item.text)
            if latex or img is not None:
                self._emit(Formula(latex=latex, image=img, dpi=dpi or 200.0, page=self._page_of(item)))
        elif isinstance(item, TableItem):
            self._table(item)
        elif isinstance(item, PictureItem):
            self._picture(item)
        elif isinstance(item, (KeyValueItem, FormItem)):
            self._key_values(item)
        elif isinstance(item, TextItem):
            self._text(item)
        elif isinstance(item, DocItem) and getattr(item, "text", None):
            self._text(item)
        # children of plain text items (rare) are content too
        if isinstance(item, (TextItem, SectionHeaderItem)) and not isinstance(item, ListItem):
            for child_ref in getattr(item, "children", []) or []:
                self._visit(child_ref.resolve(self.doc), depth)

    def _first_page(self, group) -> int | None:
        for child_ref in group.children:
            page = self._page_of(child_ref.resolve(self.doc))
            if page:
                return page
        return None

    def _inline(self, group) -> tuple[str, str]:
        texts, marks = [], []
        for child_ref in group.children:
            child = child_ref.resolve(self.doc)
            self._consumed.add(child.self_ref)
            if isinstance(child, GroupItem):
                t, m = self._inline(child)
            elif isinstance(child, FormulaItem):
                t = clean(child.text)
                m = f"<i>{escape(t, quote=False)}</i>" if t else ""
            elif isinstance(child, CodeItem):
                t = clean(child.text)
                m = f'<font face="Courier">{escape(t, quote=False)}</font>' if t else ""
            else:
                t, m = clean(getattr(child, "text", "")), _markup(child)
            if t:
                texts.append(t)
                marks.append(m)
        return " ".join(texts), " ".join(marks)

    def _list_item(self, item: ListItem, depth: int, index: int) -> None:
        text, markup = clean(item.text), _markup(item)
        children = list(item.children or [])
        if not text and children:  # rich list item: text lives in an inline group
            first = children[0].resolve(self.doc)
            if isinstance(first, GroupItem) and first.label == GroupLabel.INLINE:
                text, markup = self._inline(first)
                children = children[1:]
        if text:
            marker = _norm_marker(getattr(item, "marker", None), bool(getattr(item, "enumerated", False)), index)
            self._emit(ListEntry(text=text, markup=markup, level=min(depth, 4), marker=marker,
                                 page=self._page_of(item)))
        for child_ref in children:
            self._visit(child_ref.resolve(self.doc), depth + 1)

    def _text(self, item) -> None:
        label = getattr(item, "label", None)
        if label in (DocItemLabel.PAGE_HEADER, DocItemLabel.PAGE_FOOTER, DocItemLabel.MARKER,
                     DocItemLabel.EMPTY_VALUE):
            return
        text, markup = clean(getattr(item, "text", "")), _markup(item)
        if not text:
            return
        kind = "body"
        if label == DocItemLabel.CAPTION:
            kind = "caption"
        elif label == DocItemLabel.FOOTNOTE:
            kind = "footnote"
        elif label == DocItemLabel.REFERENCE:
            kind = "reference"
        elif label == DocItemLabel.CHECKBOX_SELECTED:
            text, markup = f"[x] {text}", f"[x] {markup}"
        elif label == DocItemLabel.CHECKBOX_UNSELECTED:
            text, markup = f"[ ] {text}", f"[ ] {markup}"
        self._emit(Para(text=text, markup=markup, kind=kind, page=self._page_of(item)))

    def _table(self, item: TableItem) -> None:
        self._consume_refs(item)
        if not self.include_tables:
            return
        caption = self._caption(item)
        data = item.data
        nrows, ncols = int(data.num_rows or 0), int(data.num_cols or 0)
        if nrows == 0 or ncols == 0 or not data.table_cells:
            img, dpi = self._crop(item)  # structure unknown: print the region as an image
            if img is not None:
                self._emit(Figure(image=img, caption=caption, dpi=dpi, page=self._page_of(item)))
            return
        grid = [["" for _ in range(ncols)] for _ in range(nrows)]
        header = [[False] * ncols for _ in range(nrows)]
        spans: list[tuple[int, int, int, int]] = []
        for cell in data.table_cells:
            r0, c0 = int(cell.start_row_offset_idx), int(cell.start_col_offset_idx)
            r1 = max(r0, int(cell.end_row_offset_idx) - 1)
            c1 = max(c0, int(cell.end_col_offset_idx) - 1)
            if not (0 <= r0 < nrows and 0 <= c0 < ncols):
                continue
            r1, c1 = min(r1, nrows - 1), min(c1, ncols - 1)
            grid[r0][c0] = clean(cell.text)
            if cell.column_header:
                for r in range(r0, r1 + 1):
                    header[r][c0] = True
            if r1 > r0 or c1 > c0:
                spans.append((c0, r0, c1, r1))
        header_rows = 0
        for r in range(min(nrows - 1, 4)):
            if any(header[r]) and all(header[r][c] or not grid[r][c] for c in range(ncols)):
                header_rows += 1
            else:
                break
        self._emit(TableBlock(grid=grid, header_rows=header_rows, spans=_dedupe_spans(spans),
                              caption=caption, page=self._page_of(item)))

    def _picture(self, item: PictureItem) -> None:
        self._consume_refs(item)
        if not self.include_images:
            return
        caption = self._caption(item)
        description = ""
        meta = getattr(item, "meta", None)
        if meta is not None and getattr(meta, "description", None) is not None:
            description = clean(getattr(meta.description, "text", ""))
        img, dpi = None, 0.0
        try:
            img = item.get_image(self.doc)
            if img is not None and item.image is not None:
                dpi = float(item.image.dpi or 144)
        except Exception:
            img = None
        if img is None:
            img, dpi = self._crop(item)
        if img is None:
            if caption:
                self._emit(Para(text=f"[Figure] {caption}", markup=f"<i>[Figure]</i> {escape(caption, quote=False)}",
                                kind="caption", page=self._page_of(item)))
            return
        if img.width < 12 or img.height < 12:
            return  # specks and separators
        self._emit(Figure(image=img, caption=caption, description=description, dpi=dpi or 144.0,
                          page=self._page_of(item)))

    def _key_values(self, item) -> None:
        graph = getattr(item, "graph", None)
        cells = list(getattr(graph, "cells", None) or [])
        for cell in cells:
            text = clean(getattr(cell, "text", ""))
            if text:
                self._emit(Para(text=text, markup=escape(text, quote=False), page=self._page_of(item)))


def _dedupe_spans(spans):
    seen, out = set(), []
    for s in spans:
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out


def build_blocks(doc: DoclingDocument, source: SourcePages | None = None, *,
                 include_images: bool = True, include_tables: bool = True,
                 keep_page_breaks: bool = False) -> tuple[list[Block], str | None]:
    builder = IRBuilder(doc, source, include_images=include_images,
                        include_tables=include_tables, keep_page_breaks=keep_page_breaks)
    blocks = builder.build()
    title = builder.title
    if title is None:
        for b in blocks[:4]:
            if isinstance(b, Heading) and b.level == 1:
                title = b.text
                break
    return blocks, title
