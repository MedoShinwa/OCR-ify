"""Font discovery and registration for the A4 renderer.

ReportLab's built-in fonts only cover Latin-1, so we register TrueType fonts
found on the machine (Windows fonts first) and pick a fallback font per
paragraph when the main font lacks glyphs (Arabic, CJK, Greek, ...).
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

from reportlab.lib.fonts import addMapping
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

log = logging.getLogger("ocrify.fonts")

# (display name, regular, bold, italic, bold-italic). "file.ttc#N" selects a
# sub-font inside a TrueType collection. Missing styles fall back to regular.
Candidate = tuple[str, str, str | None, str | None, str | None]

SANS: list[Candidate] = [
    ("Segoe UI", "segoeui.ttf", "segoeuib.ttf", "segoeuii.ttf", "segoeuiz.ttf"),
    ("Arial", "arial.ttf", "arialbd.ttf", "ariali.ttf", "arialbi.ttf"),
    ("Noto Sans", "NotoSans-Regular.ttf", "NotoSans-Bold.ttf", "NotoSans-Italic.ttf", "NotoSans-BoldItalic.ttf"),
    ("DejaVu Sans", "DejaVuSans.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans-Oblique.ttf", "DejaVuSans-BoldOblique.ttf"),
    ("Liberation Sans", "LiberationSans-Regular.ttf", "LiberationSans-Bold.ttf", "LiberationSans-Italic.ttf", "LiberationSans-BoldItalic.ttf"),
    ("Vera", "Vera.ttf", "VeraBd.ttf", "VeraIt.ttf", "VeraBI.ttf"),  # ships with ReportLab
]
SERIF: list[Candidate] = [
    ("Georgia", "georgia.ttf", "georgiab.ttf", "georgiai.ttf", "georgiaz.ttf"),
    ("Times New Roman", "times.ttf", "timesbd.ttf", "timesi.ttf", "timesbi.ttf"),
    ("Noto Serif", "NotoSerif-Regular.ttf", "NotoSerif-Bold.ttf", "NotoSerif-Italic.ttf", "NotoSerif-BoldItalic.ttf"),
    ("DejaVu Serif", "DejaVuSerif.ttf", "DejaVuSerif-Bold.ttf", "DejaVuSerif-Italic.ttf", "DejaVuSerif-BoldItalic.ttf"),
    ("Liberation Serif", "LiberationSerif-Regular.ttf", "LiberationSerif-Bold.ttf", "LiberationSerif-Italic.ttf", "LiberationSerif-BoldItalic.ttf"),
]
MONO: list[Candidate] = [
    ("Consolas", "consola.ttf", "consolab.ttf", "consolai.ttf", "consolaz.ttf"),
    ("DejaVu Sans Mono", "DejaVuSansMono.ttf", "DejaVuSansMono-Bold.ttf", "DejaVuSansMono-Oblique.ttf", "DejaVuSansMono-BoldOblique.ttf"),
    ("Liberation Mono", "LiberationMono-Regular.ttf", "LiberationMono-Bold.ttf", "LiberationMono-Italic.ttf", "LiberationMono-BoldItalic.ttf"),
    ("Courier New", "cour.ttf", "courbd.ttf", "couri.ttf", "courbi.ttf"),
    ("Vera Mono", "VeraMono.ttf", "VeraMoBd.ttf", "VeraMoIt.ttf", "VeraMoBI.ttf"),
]
# Wide-coverage fonts tried, in order, for paragraphs the main font can't draw.
# Arabic text is drawn with presentation forms, which these fonts include.
FALLBACK: list[Candidate] = [
    ("Segoe UI", "segoeui.ttf", "segoeuib.ttf", "segoeuii.ttf", "segoeuiz.ttf"),
    ("Arial", "arial.ttf", "arialbd.ttf", "ariali.ttf", "arialbi.ttf"),
    ("Tahoma", "tahoma.ttf", "tahomabd.ttf", None, None),
    ("Times New Roman", "times.ttf", "timesbd.ttf", "timesi.ttf", "timesbi.ttf"),
    ("DejaVu Sans", "DejaVuSans.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans-Oblique.ttf", "DejaVuSans-BoldOblique.ttf"),
    ("Nirmala UI", "Nirmala.ttf", "NirmalaB.ttf", None, None),
    ("Microsoft YaHei", "msyh.ttc#0", "msyhbd.ttc#0", None, None),
    ("Yu Gothic", "YuGothR.ttc#0", "YuGothB.ttc#0", None, None),
    ("Malgun Gothic", "malgun.ttf", "malgunbd.ttf", None, None),
    ("Noto Sans CJK", "NotoSansCJK-Regular.ttc#0", "NotoSansCJK-Bold.ttc#0", None, None),
    ("Segoe UI Symbol", "seguisym.ttf", None, None, None),
    ("FreeSerif", "FreeSerif.ttf", "FreeSerifBold.ttf", "FreeSerifItalic.ttf", "FreeSerifBoldItalic.ttf"),
]


def _font_dirs() -> list[Path]:
    dirs: list[Path] = [Path(__file__).resolve().parent.parent / "fonts"]  # optional bundled fonts
    if sys.platform == "win32":
        windir = os.environ.get("WINDIR", r"C:\Windows")
        dirs.append(Path(windir) / "Fonts")
        local = os.environ.get("LOCALAPPDATA")
        if local:
            dirs.append(Path(local) / "Microsoft" / "Windows" / "Fonts")
    elif sys.platform == "darwin":
        dirs += [Path("/System/Library/Fonts"), Path("/Library/Fonts"), Path.home() / "Library" / "Fonts"]
    else:
        dirs += [Path("/usr/share/fonts"), Path("/usr/local/share/fonts"),
                 Path.home() / ".fonts", Path.home() / ".local" / "share" / "fonts"]
    try:
        import reportlab
        dirs.append(Path(reportlab.__file__).resolve().parent / "fonts")
    except Exception:  # pragma: no cover
        pass
    return dirs


_index: dict[str, Path] | None = None
_index_lock = threading.Lock()


def _font_index() -> dict[str, Path]:
    """Lower-case file name -> path, for every font file we can find."""
    global _index
    with _index_lock:
        if _index is None:
            idx: dict[str, Path] = {}
            for base in _font_dirs():
                if not base.is_dir():
                    continue
                for root, _dirs, files in os.walk(base):
                    for name in files:
                        if name.lower().endswith((".ttf", ".ttc", ".otf")):
                            idx.setdefault(name.lower(), Path(root) / name)
            _index = idx
        return _index


@dataclass
class Family:
    name: str          # ReportLab family name (use with fontName=...)
    display: str       # human-readable font name
    regular: str
    bold: str
    italic: str
    bold_italic: str
    builtin: bool = False

    def glyphs(self) -> dict | None:
        if self.builtin:
            return None
        return pdfmetrics.getFont(self.regular).face.charToGlyph


_registered: dict[str, Family] = {}
_reg_lock = threading.Lock()


def _load_ttf(internal: str, spec: str) -> bool:
    file_name, _, sub = spec.partition("#")
    path = _font_index().get(file_name.lower())
    if path is None:
        return False
    try:
        if file_name.lower().endswith(".otf"):
            return False  # CFF-based OpenType isn't supported by ReportLab
        font = TTFont(internal, str(path), subfontIndex=int(sub or 0))
        pdfmetrics.registerFont(font)
        return True
    except Exception as exc:  # corrupt/unsupported font file
        log.debug("Cannot load font %s: %s", path, exc)
        return False


def _register(prefix: str, cand: Candidate) -> Family | None:
    display, reg, bold, ital, boldital = cand
    key = f"{prefix}:{display}"
    with _reg_lock:
        if key in _registered:
            return _registered[key]
        base = f"OCR-{prefix}-{display.replace(' ', '')}"
        if not _load_ttf(base, reg):
            return None
        names = {"regular": base}
        for style, spec in (("bold", bold), ("italic", ital), ("bold_italic", boldital)):
            names[style] = base
            if spec and _load_ttf(f"{base}-{style}", spec):
                names[style] = f"{base}-{style}"
        if names["bold_italic"] == base and names["bold"] != base:
            names["bold_italic"] = names["bold"]
        addMapping(base, 0, 0, names["regular"])
        addMapping(base, 1, 0, names["bold"])
        addMapping(base, 0, 1, names["italic"])
        addMapping(base, 1, 1, names["bold_italic"])
        fam = Family(base, display, names["regular"], names["bold"], names["italic"], names["bold_italic"])
        _registered[key] = fam
        return fam


BUILTIN_SANS = Family("Helvetica", "Helvetica", "Helvetica", "Helvetica-Bold", "Helvetica-Oblique", "Helvetica-BoldOblique", True)
BUILTIN_SERIF = Family("Times-Roman", "Times", "Times-Roman", "Times-Bold", "Times-Italic", "Times-BoldItalic", True)
BUILTIN_MONO = Family("Courier", "Courier", "Courier", "Courier-Bold", "Courier-Oblique", "Courier-BoldOblique", True)


def _first(prefix: str, cands: list[Candidate], fallback: Family) -> Family:
    for cand in cands:
        fam = _register(prefix, cand)
        if fam is not None:
            return fam
    return fallback


class FontSet:
    """The fonts used for one rendered document."""

    def __init__(self, style: str = "sans") -> None:
        if style == "serif":
            self.body = _first("serif", SERIF, BUILTIN_SERIF)
        else:
            self.body = _first("sans", SANS, BUILTIN_SANS)
        self.heading = self.body if style == "serif" else _first("sans", SANS, BUILTIN_SANS)
        self.mono = _first("mono", MONO, BUILTIN_MONO)
        self._fallbacks: list[Family] | None = None
        self._cache: dict[tuple[str, frozenset], Family] = {}
        log.info("Fonts: body=%s mono=%s", self.body.display, self.mono.display)

    def _fallback_families(self) -> list[Family]:
        if self._fallbacks is None:
            fams = []
            for cand in FALLBACK:
                fam = _register("fb", cand)
                if fam is not None:
                    fams.append(fam)
            self._fallbacks = fams
        return self._fallbacks

    def family_for(self, text: str, preferred: Family | None = None) -> Family:
        """Best family to draw `text`: the preferred one if it has every glyph."""
        preferred = preferred or self.body
        chars = frozenset(c for c in text if ord(c) > 0x7F and not c.isspace())
        if not chars:
            return preferred
        key = (preferred.name, chars)
        if key in self._cache:
            return self._cache[key]

        def missing(fam: Family) -> int:
            glyphs = fam.glyphs()
            if glyphs is None:  # built-in font: Latin-1 / cp1252 only
                return sum(1 for c in chars if not _cp1252(c))
            return sum(1 for c in chars if ord(c) not in glyphs)

        best, best_missing = preferred, missing(preferred)
        if best_missing:
            for fam in self._fallback_families():
                m = missing(fam)
                if m < best_missing:
                    best, best_missing = fam, m
                    if m == 0:
                        break
        self._cache[key] = best
        return best

    def safe_text(self, text: str, family: Family) -> str:
        """Built-in fonts can't encode most Unicode; replace what they can't draw."""
        if not family.builtin:
            return text
        return "".join(c if _cp1252(c) else "?" for c in text)


def _cp1252(ch: str) -> bool:
    try:
        ch.encode("cp1252")
        return True
    except UnicodeEncodeError:
        return False
