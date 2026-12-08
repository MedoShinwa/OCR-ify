"""Extractive summary: keep the most informative sentences, in their order.

No language model is involved (the Docling models convert documents; they
don't summarize), so this runs instantly on any CPU. Sentences are scored by
how many of the document's frequent content words they contain, with a boost
for the opening sentence of each section.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from html import escape

from .ir import Block, Code, Figure, Formula, Heading, ListEntry, PageBreakMark, Para, TableBlock

_STOP_EN = set("""
a about above after again against all also am an and any are as at be because been before being below
between both but by can could did do does doing down during each few for from further had has have
having he her here hers herself him himself his how however i if in into is it its itself just let me
more most my myself no nor not now of off on once only or other our ours ourselves out over own same
she should so some such than that the their theirs them themselves then there these they this those
through to too under until up us very was we were what when where which while who whom why will with
would you your yours yourself yourselves may might must shall within without upon via per thus therefore
hence also et al fig figure table eq page pp vol one two three new use used using based shown show shows
""".split())
_STOP_AR = set("""
في من على إلى الى عن مع هذا هذه ذلك تلك التي الذي الذين التى كان كانت يكون تكون أن ان إن لا لم لن ما
هو هي هم هن نحن أنا انت أنت كل بعض أو او ثم قد لقد حتى إذا اذا كما بين عند غير بل لكن وقد وهو وهي وفي
ومن وعلى أي اي منذ خلال حول دون ضمن أيضا ايضا عليه عليها فيه فيها به بها له لها لهم منه منها
""".split())
STOPWORDS = _STOP_EN | _STOP_AR

_ABBREV = re.compile(r"\b(e\.g|i\.e|et al|etc|vs|fig|figs|eq|eqs|no|dr|mr|mrs|ms|prof|st|approx|ca|cf|resp|sec|ch)\.",
                     re.IGNORECASE)
_SPLIT = re.compile(r"(?<=[.!?؟。！？])\s+")
_WORD = re.compile(r"\w+", re.UNICODE)


def split_sentences(text: str) -> list[str]:
    protected = _ABBREV.sub(lambda m: m.group(0).replace(".", "․"), text)
    parts = [p.replace("․", ".").strip() for p in _SPLIT.split(protected)]
    return [p for p in parts if p]


def _words(sentence: str) -> list[str]:
    return [w for w in (t.lower() for t in _WORD.findall(sentence))
            if len(w) > 2 and not w.isdigit() and w not in STOPWORDS]


class _Sentence:
    __slots__ = ("block", "index", "text", "words", "section", "first_in_section", "score", "keep")

    def __init__(self, block, index, text, section, first):
        self.block, self.index, self.text = block, index, text
        self.words = _words(text)
        self.section, self.first_in_section = section, first
        self.score, self.keep = 0.0, False


def summarize(blocks: list[Block], ratio: float = 0.3, *, keep_tables: bool = True,
              keep_figures: bool = True, key_points: int = 5) -> tuple[list[Block], dict]:
    """Return (summary blocks, stats)."""
    sentences: list[_Sentence] = []
    section = 0
    seen_in_section = False
    for b in blocks:
        if isinstance(b, Heading):
            section += 1
            seen_in_section = False
        elif (isinstance(b, Para) and b.kind == "body") or isinstance(b, ListEntry):
            for i, s in enumerate(split_sentences(b.text)):
                sentences.append(_Sentence(b, i, s, section, not seen_in_section))
                seen_in_section = True

    total_words = sum(len(s.text.split()) for s in sentences)
    stats = {"sentences": len(sentences), "words": total_words, "kept_words": 0, "ratio": ratio}
    if not sentences:
        return [b for b in blocks if not isinstance(b, PageBreakMark)], stats

    freq = Counter(w for s in sentences for w in s.words)
    top = max(freq.values()) if freq else 1
    weight = {w: c / top for w, c in freq.items()}
    for s in sentences:
        n = len(s.text.split())
        if not s.words:
            continue
        s.score = sum(weight[w] for w in set(s.words)) / (math.sqrt(len(s.words)) + 1)
        if s.first_in_section:
            s.score *= 1.3
        if n < 5:
            s.score *= 0.4
        elif n > 60:
            s.score *= 0.75
        if isinstance(s.block, ListEntry):
            s.score *= 1.1

    # Repeated sentences (running text, boilerplate) only count once.
    seen_text: set[str] = set()
    for s in sentences:
        key = " ".join(s.words)
        if key in seen_text:
            s.score = 0.0
        else:
            seen_text.add(key)

    target = max(25, int(total_words * ratio))
    kept = 0
    # Pass 1: the best sentence of every section, best sections first.
    best_by_section: dict[int, _Sentence] = {}
    for s in sentences:
        cur = best_by_section.get(s.section)
        if s.score > 0 and (cur is None or s.score > cur.score):
            best_by_section[s.section] = s
    for s in sorted(best_by_section.values(), key=lambda x: -x.score):
        if kept >= target:
            break
        s.keep = True
        kept += len(s.text.split())
    # Pass 2: fill up with the best remaining sentences.
    for s in sorted(sentences, key=lambda x: -x.score):
        if kept >= target:
            break
        if not s.keep and s.score > 0:
            s.keep = True
            kept += len(s.text.split())
    stats["kept_words"] = kept

    # Key points: the strongest sentences overall, shortish ones preferred.
    points = [s for s in sorted(sentences, key=lambda x: -x.score)
              if 6 <= len(s.text.split()) <= 45][:key_points]
    points.sort(key=lambda s: sentences.index(s))

    kept_by_block: dict[int, list[str]] = {}
    for s in sentences:
        if s.keep:
            kept_by_block.setdefault(id(s.block), []).append(s.text)

    out: list[Block] = []
    pending_headings: list[Heading] = []

    def flush():
        out.extend(pending_headings)
        pending_headings.clear()

    for b in blocks:
        if isinstance(b, Heading):
            if b.level == 0:
                out.append(b)
                continue
            # drop pending headings at the same or deeper level: their section was empty
            while pending_headings and pending_headings[-1].level >= b.level:
                pending_headings.pop()
            pending_headings.append(b)
        elif isinstance(b, (Para, ListEntry)):
            texts = kept_by_block.get(id(b))
            if not texts:
                continue
            flush()
            text = " ".join(texts)
            markup = escape(text, quote=False) if text != b.text else b.markup
            if isinstance(b, ListEntry):
                out.append(ListEntry(text=text, markup=markup, level=b.level, marker=b.marker, page=b.page))
            else:
                out.append(Para(text=text, markup=markup, kind=b.kind, page=b.page))
        elif isinstance(b, TableBlock) and keep_tables:
            flush()
            out.append(b)
        elif isinstance(b, Figure) and keep_figures:
            big = b.image.width * b.image.height >= 160 * 120
            if b.caption or big:
                flush()
                out.append(b)
        # Code, formulas, captions, footnotes and page breaks are left out.

    if points:
        bullets = [ListEntry(text=s.text, markup=escape(s.text, quote=False), marker="•")
                   for s in points]
        insert_at = 1 if out and isinstance(out[0], Heading) and out[0].level == 0 else 0
        out[insert_at:insert_at] = [Heading(text="Key points", level=1), *bullets,
                                    Heading(text="Condensed text", level=1)]
    return out, stats


__all__ = ["summarize", "split_sentences", "Code", "Formula"]
