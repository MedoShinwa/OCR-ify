"""DoclingDocument -> printable A4 PDF (full and/or summary) + optional exports."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from docling_core.types.doc import DoclingDocument, ImageRefMode

from ..options import JobOptions
from .a4 import render_pdf
from .ir import DocMeta, build_blocks
from .source_pages import SourcePages
from .summarize import summarize

log = logging.getLogger("ocrify.render")


@dataclass
class RenderResult:
    files: dict[str, Path] = field(default_factory=dict)   # kind -> path
    pages: dict[str, int] = field(default_factory=dict)    # kind -> A4 page count
    title: str = ""
    summary_stats: dict = field(default_factory=dict)


def pretty_name(stem: str) -> str:
    name = re.sub(r"[_\-]+", " ", stem).strip()
    return name[:1].upper() + name[1:] if name else "Document"


def safe_file_stem(name: str) -> str:
    """File-name friendly stem (letters of any language, digits, space, . _ -)."""
    stem = re.sub(r"[^\w .\-]+", " ", name, flags=re.UNICODE)
    stem = re.sub(r"\s+", " ", stem).strip(" .")
    return stem[:80] or "document"


def render_outputs(doc: DoclingDocument, *, source_path: Path | None, meta: DocMeta,
                   opts: JobOptions, out_dir: Path, base_name: str,
                   progress=lambda msg: None) -> RenderResult:
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = safe_file_stem(Path(base_name).stem)
    result = RenderResult()
    source = SourcePages(source_path)
    try:
        progress("Reading the document structure…")
        blocks, detected_title = build_blocks(
            doc, source, include_images=opts.include_images, include_tables=opts.include_tables,
            keep_page_breaks=opts.keep_page_breaks)
    finally:
        source.close()
    meta.title = opts.title.strip() or detected_title or pretty_name(Path(base_name).stem)
    result.title = meta.title

    if opts.make_full:
        progress("Laying out the printable A4 PDF…")
        path = out_dir / f"{stem} - printable.pdf"
        result.pages["full"] = render_pdf(blocks, meta, opts, path)
        result.files["full"] = path

    if opts.make_summary:
        progress("Writing the summary…")
        sblocks, stats = summarize(blocks, opts.summary_ratio, keep_tables=opts.include_tables,
                                   keep_figures=opts.include_images)
        result.summary_stats = stats
        pct = round(100 * stats["kept_words"] / stats["words"]) if stats.get("words") else 0
        note = (f"Summary: the key points and the most informative sentences, picked automatically "
                f"(about {pct}% of the original text, {stats['kept_words']:,} of {stats['words']:,} words)."
                + (" Tables and figures are kept." if opts.include_tables or opts.include_images else ""))
        path = out_dir / f"{stem} - summary.pdf"
        result.pages["summary"] = render_pdf(sblocks, meta, opts, path, summary_note=note, label="Summary")
        result.files["summary"] = path

    if opts.export_md:
        progress("Exporting Markdown…")
        path = out_dir / f"{stem}.md"
        doc.save_as_markdown(path, artifacts_dir=out_dir / f"{stem}_images", image_mode=ImageRefMode.REFERENCED)
        result.files["md"] = path
    if opts.export_html:
        progress("Exporting HTML…")
        path = out_dir / f"{stem}.html"
        doc.save_as_html(path, image_mode=ImageRefMode.EMBEDDED)
        result.files["html"] = path
    if opts.export_json:
        progress("Exporting Docling JSON…")
        path = out_dir / f"{stem}.docling.json"
        doc.save_as_json(path, image_mode=ImageRefMode.EMBEDDED)
        result.files["json"] = path
    return result


__all__ = ["render_outputs", "RenderResult", "DocMeta", "pretty_name", "safe_file_stem"]
