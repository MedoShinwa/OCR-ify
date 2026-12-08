import threading

import pytest
from PIL import Image

from ocrify.engine import Cancelled, ConversionError, count_pages
from ocrify.options import JobOptions


def test_count_pages(sample_pdf, tmp_path):
    assert count_pages(sample_pdf) == 5
    img = tmp_path / "scan.png"
    Image.new("RGB", (50, 50), "white").save(img)
    assert count_pages(img) == 1
    tif = tmp_path / "scan.tiff"
    frames = [Image.new("RGB", (40, 40), c) for c in ("white", "gray", "black")]
    frames[0].save(tif, save_all=True, append_images=frames[1:])
    assert count_pages(tif) == 3
    bad = tmp_path / "notes.txt"
    bad.write_text("x")
    with pytest.raises(ConversionError):
        count_pages(bad)


def test_chunked_conversion_with_progress(native_engine, sample_pdf):
    events = []
    opts = JobOptions(engine="fast", page_from=2, page_to=5)
    res = native_engine.convert(sample_pdf, opts, lambda m, d, t: events.append((d, t)), threading.Event())
    assert res.pages == [2, 3, 4, 5] and res.total_pages == 5
    assert sorted(res.document.pages) == [2, 3, 4, 5]  # original page numbers survive chunking
    done = [d for d, _ in events]
    assert done == sorted(done) and done[-1] == 4
    text = res.document.export_to_markdown()
    assert "Chapter 2" in text and "Chapter 5" in text and "Chapter 1" not in text


def test_cancel_between_chunks(native_engine, sample_pdf):
    cancel = threading.Event()

    def progress(msg, done, total):
        if done >= 1:
            cancel.set()

    with pytest.raises(Cancelled):
        native_engine.convert(sample_pdf, JobOptions(engine="vlm"), progress, cancel)


def test_page_out_of_range(native_engine, sample_pdf):
    with pytest.raises(ConversionError):
        native_engine.convert(sample_pdf, JobOptions(page_from=9), lambda *a: None, threading.Event())


def test_render_crops_from_source(native_engine, sample_pdf, tmp_path):
    from ocrify.render.source_pages import SourcePages
    res = native_engine.convert(sample_pdf, JobOptions(engine="fast"), lambda *a: None, threading.Event())
    item = next(t for t in res.document.texts if t.text.startswith("Chapter 3"))
    prov = item.prov[0]
    page = res.document.pages[prov.page_no]
    src = SourcePages(sample_pdf)
    crop = src.crop(prov.page_no, prov.bbox, page.size.width, page.size.height)
    src.close()
    assert crop is not None and crop.width > crop.height  # a one-line heading strip


def test_page_numbers_survive_multi_chunk_ranges(native_engine, sample_pdf):
    # the 500M engine converts one page per chunk; a range not starting at page 1
    # must keep the source page numbers after the chunks are joined
    res = native_engine.convert(sample_pdf, JobOptions(engine="vlm", page_from=3, page_to=5),
                                lambda *a: None, threading.Event())
    assert sorted(res.document.pages) == [3, 4, 5]
    provs = {it.prov[0].page_no for it, _ in res.document.iterate_items() if it.prov}
    assert provs == {3, 4, 5}
    heading = next(t for t in res.document.texts if t.text.startswith("Chapter 4"))
    assert heading.prov[0].page_no == 4
