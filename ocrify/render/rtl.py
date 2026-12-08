"""Right-to-left (Arabic, Persian, Urdu, Hebrew) and mixed-direction text.

ReportLab draws glyphs left to right and doesn't join Arabic letters, so we
1. reshape Arabic into its contextual presentation forms (arabic-reshaper),
2. wrap the text into lines in *logical* order, then
3. reorder each line visually with the Unicode bidi algorithm (python-bidi).
Reordering after wrapping keeps the line order correct on multi-line paragraphs.
"""

from __future__ import annotations

import re
import unicodedata

from reportlab.lib.colors import Color, black
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.platypus import Flowable

try:  # python-bidi >= 0.5
    from bidi import get_display as _get_display
except ImportError:  # pragma: no cover - old python-bidi
    from bidi.algorithm import get_display as _get_display

try:
    import arabic_reshaper
    _reshaper = arabic_reshaper.ArabicReshaper(configuration={
        "delete_harakat": False,
        "support_ligatures": True,
    })
except Exception:  # pragma: no cover
    _reshaper = None

_ARABIC_RE = re.compile("[؀-ۿݐ-ݿࢠ-ࣿﭐ-﷿ﹰ-﻿]")


def has_rtl(text: str) -> bool:
    return any(unicodedata.bidirectional(c) in ("R", "AL") for c in text)


def base_direction(text: str) -> str:
    """'rtl' or 'ltr', decided by the first strongly-directional character."""
    for c in text:
        bd = unicodedata.bidirectional(c)
        if bd in ("R", "AL"):
            return "rtl"
        if bd == "L":
            return "ltr"
    return "ltr"


def shape(text: str) -> str:
    if _reshaper is not None and _ARABIC_RE.search(text):
        try:
            return _reshaper.reshape(text)
        except Exception:
            return text
    return text


def visual(line: str, rtl: bool) -> str:
    try:
        return _get_display(line, base_dir="R" if rtl else "L")
    except Exception:
        return line


class BidiParagraph(Flowable):
    """A plain-text paragraph with correct bidi ordering and Arabic shaping.

    Supports page/column splitting, a hanging bullet and a background colour,
    so it can replace a ReportLab Paragraph for any RTL or mixed text.
    """

    def __init__(self, text: str, font: str, size: float, leading: float, *,
                 rtl: bool | None = None, align: str | None = None,
                 color: Color = black, space_before: float = 0, space_after: float = 0,
                 indent: float = 0, bullet: str | None = None, bullet_font: str | None = None,
                 back_color: Color | None = None, _lines: list[str] | None = None) -> None:
        super().__init__()
        self.text = " ".join(text.split())
        self.font, self.size, self.leading = font, size, leading
        self.rtl = base_direction(self.text) == "rtl" if rtl is None else rtl
        self.align = align or ("right" if self.rtl else "left")
        self.color = color
        self.spaceBefore, self.spaceAfter = space_before, space_after
        self.indent = indent
        self.bullet = bullet
        self.bullet_font = bullet_font or font
        self.back_color = back_color
        self._shaped = shape(self.text)
        self._lines = _lines
        self._fixed = _lines is not None   # pieces produced by split() keep their lines
        self._lines_width = -1.0
        self._width = 0.0

    # -- layout ---------------------------------------------------------------
    def _measure(self, s: str) -> float:
        return stringWidth(s, self.font, self.size)

    def _wrap_lines(self, width: float) -> list[str]:
        width = max(width - self.indent, self.size * 2)
        lines: list[str] = []
        current = ""
        for word in self._shaped.split(" "):
            if not word:
                continue
            candidate = f"{current} {word}" if current else word
            if self._measure(candidate) <= width:
                current = candidate
                continue
            if current:
                lines.append(current)
            # A single word wider than the line: break it by characters.
            while self._measure(word) > width and len(word) > 1:
                cut = len(word)
                while cut > 1 and self._measure(word[:cut]) > width:
                    cut -= 1
                lines.append(word[:cut])
                word = word[cut:]
            current = word
        if current:
            lines.append(current)
        return lines or [""]

    def wrap(self, availWidth, availHeight):
        self._width = availWidth
        if self._lines is None or (not self._fixed and abs(self._lines_width - availWidth) > 0.5):
            self._lines = self._wrap_lines(availWidth)
            self._lines_width = availWidth
        self.height = len(self._lines) * self.leading
        return availWidth, self.height

    def split(self, availWidth, availHeight):
        if self._lines is None or (not self._fixed and abs(self._lines_width - availWidth) > 0.5):
            self._lines = self._wrap_lines(availWidth)
            self._lines_width = availWidth
        n = int((availHeight + 1e-6) // self.leading)
        if n <= 0 or n >= len(self._lines):
            return [] if n <= 0 else [self]
        if n == 1 and len(self._lines) > 2:
            return []  # avoid a lonely first line (orphan)
        first = self._clone(self._lines[:n], space_after=0, bullet=self.bullet)
        rest = self._clone(self._lines[n:], space_before=0, bullet=None)
        return [first, rest]

    def _clone(self, lines, *, space_before=None, space_after=None, bullet=None):
        return BidiParagraph(
            self.text, self.font, self.size, self.leading, rtl=self.rtl, align=self.align,
            color=self.color,
            space_before=self.spaceBefore if space_before is None else space_before,
            space_after=self.spaceAfter if space_after is None else space_after,
            indent=self.indent, bullet=bullet, bullet_font=self.bullet_font,
            back_color=self.back_color, _lines=lines)

    # -- drawing ----------------------------------------------------------------
    def draw(self):
        c = self.canv
        if self.back_color is not None:
            c.setFillColor(self.back_color)
            c.rect(-3, -3, self._width + 6, self.height + 6, stroke=0, fill=1)
        c.setFillColor(self.color)
        c.setFont(self.font, self.size)
        descent = (self.leading - self.size) / 2 + self.size * 0.22
        for i, line in enumerate(self._lines or []):
            y = self.height - (i + 1) * self.leading + descent
            text = visual(line, self.rtl)
            if self.align == "right":
                c.drawRightString(self._width - (self.indent if self.rtl else 0), y, text)
            elif self.align == "center":
                c.drawCentredString(self._width / 2, y, text)
            else:
                c.drawString(self.indent if not self.rtl else 0, y, text)
            if i == 0 and self.bullet:
                c.setFont(self.bullet_font, self.size)
                if self.rtl:
                    c.drawRightString(self._width, y, self.bullet)
                else:
                    c.drawString(max(0, self.indent - self.size * 1.1), y, self.bullet)
                c.setFont(self.font, self.size)
