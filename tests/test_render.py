from pathlib import Path

import pypdfium2 as pdfium

from ocrify.options import JobOptions
from ocrify.render import DocMeta, render_outputs
from ocrify.render.ir import Figure, Heading, Para, TableBlock, build_blocks
from ocrify.render.rtl import BidiParagraph, base_direction
from ocrify.render.summarize import split_sentences, summarize
from ocrify.sample import build_sample_document


def _text_of(pdf_path: Path) -> str:
    pdf = pdfium.PdfDocument(str(pdf_path))
    try:
        return "\n".join(pdf[i].get_textpage().get_text_range() for i in range(len(pdf)))
    finally:
        pdf.close()


def test_blocks_cover_every_type_without_duplicate_captions():
    blocks, title = build_blocks(build_sample_document())
    assert title == "Home Solar Energy: A Practical Guide"
    kinds = {type(b).__name__ for b in blocks}
    assert {"Heading", "Para", "ListEntry", "TableBlock", "Figure", "Formula", "Code"} <= kinds
    captions = [b.text for b in blocks if isinstance(b, Para) and b.kind == "caption"]
    assert captions == []  # captions are printed with their table/figure only
    table = next(b for b in blocks if isinstance(b, TableBlock))
    assert table.header_rows == 2 and (0, 0, 3, 0) in table.spans
    assert next(b for b in blocks if isinstance(b, Figure)).caption.startswith("Figure 1")


def test_full_and_summary_pdfs(tmp_path):
    opts = JobOptions(make_full=True, make_summary=True, export_md=True, export_html=True, export_json=True)
    res = render_outputs(build_sample_document(), source_path=None,
                         meta=DocMeta(title="", source_name="sample.pdf", total_pages=3, pages_converted=[1, 2, 3]),
                         opts=opts, out_dir=tmp_path, base_name="sample.pdf")
    assert set(res.files) == {"full", "summary", "md", "html", "json"}
    assert res.files["full"].name == "sample - printable.pdf"
    assert res.pages["full"] >= 2 and res.pages["summary"] >= 1
    full = _text_of(res.files["full"])
    assert "Monthly results" in full and "Page 1 of" in full and "Contents" in full
    summary = _text_of(res.files["summary"])
    assert "Key points" in summary
    assert len(summary) < len(full)


def test_two_columns_and_options(tmp_path):
    opts = JobOptions(columns=2, font_style="serif", margins="narrow", include_images=False,
                      grayscale_images=True, toc=False, export_md=False)
    res = render_outputs(build_sample_document(), source_path=None, meta=DocMeta(title=""),
                         opts=opts, out_dir=tmp_path, base_name="two cols")
    assert res.pages["full"] >= 1
    assert "Contents" not in _text_of(res.files["full"])


def test_empty_document_still_renders(tmp_path):
    from docling_core.types.doc import DoclingDocument
    res = render_outputs(DoclingDocument(name="empty"), source_path=None, meta=DocMeta(title=""),
                         opts=JobOptions(export_md=False), out_dir=tmp_path, base_name="empty.pdf")
    assert res.pages["full"] == 1


def test_summary_keeps_order_and_ratio():
    blocks, _ = build_blocks(build_sample_document())
    out, stats = summarize(blocks, 0.3)
    assert stats["kept_words"] <= stats["words"]
    headings = [b.text for b in out if isinstance(b, Heading)]
    assert headings[0] == "Home Solar Energy: A Practical Guide"
    assert "Key points" in headings


def test_sentence_splitting_respects_abbreviations():
    parts = split_sentences("See Fig. 3 for details, e.g. the output. It rises in July! Does it? Yes.")
    assert parts[0] == "See Fig. 3 for details, e.g. the output."
    assert len(parts) == 4


def test_rtl_detection_and_wrapping():
    assert base_direction("مرحبا بالعالم hello") == "rtl"
    assert base_direction("hello مرحبا") == "ltr"
    p = BidiParagraph("كلمة " * 80, "Helvetica", 10, 13)
    w, h = p.wrap(200, 1000)
    assert h > 13 * 3
    first, rest = p.split(200, 13 * 3)
    assert first.wrap(200, 1000)[1] == 13 * 3 and rest.wrap(200, 1000)[1] > 0


def test_options_validation():
    o = JobOptions.from_dict({"engine": "nope", "columns": "3", "font_size": "40", "page_from": "5",
                              "page_to": "2", "make_full": "false", "make_summary": False,
                              "summary_ratio": 5, "unknown": 1})
    assert o.engine == "llama" and o.columns == 1 and o.font_size == 14
    assert (o.page_from, o.page_to) == (2, 5)
    assert o.make_full is True  # at least one PDF is always produced
    assert o.summary_ratio == 0.8
