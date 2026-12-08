import os
import sys
import tempfile
from pathlib import Path

import pytest

# Keep test data out of the user's real OCR-ify folder.
os.environ.setdefault("OCRIFY_HOME", tempfile.mkdtemp(prefix="ocrify-test-"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ocrify import settings  # noqa: E402

settings.init_environment()


@pytest.fixture
def sample_pdf(tmp_path) -> Path:
    """A 5-page PDF with real text, made with ReportLab."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    path = tmp_path / "five pages.pdf"
    c = canvas.Canvas(str(path), pagesize=A4)
    for i in range(1, 6):
        c.setFont("Helvetica-Bold", 20)
        c.drawString(72, 780, f"Chapter {i}")
        c.setFont("Helvetica", 11)
        for j in range(12):
            c.drawString(72, 740 - j * 16, f"Line {j} of page {i}: solar panels turn sunlight into power.")
        c.showPage()
    c.save()
    return path


@pytest.fixture
def native_engine():
    """The real Engine, but with Docling's model-free native PDF pipeline (no downloads)."""
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import NativePdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption
    from docling.pipeline.native_pdf_pipeline import NativePdfPipeline

    from ocrify.engine import Engine

    class NativeEngine(Engine):
        def _build(self, opts):
            po = NativePdfPipelineOptions(generate_page_images=False)
            return DocumentConverter(
                allowed_formats=[InputFormat.PDF],
                format_options={InputFormat.PDF: PdfFormatOption(pipeline_cls=NativePdfPipeline,
                                                                 pipeline_options=po)})

    return NativeEngine()
