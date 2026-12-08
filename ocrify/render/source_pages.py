"""Crop regions (figures, formulas, tables) straight from the original file.

Docling gives every item a bounding box on its source page. Rendering the
page again on demand is cheaper on RAM than keeping every page image of a
long document in memory during conversion.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from pathlib import Path

from PIL import Image

log = logging.getLogger("ocrify.source")

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}


class SourcePages:
    def __init__(self, path: Path | str | None, dpi: int = 200, cache_pages: int = 2) -> None:
        self.path = Path(path) if path else None
        self.dpi = dpi
        self._cache: OrderedDict[int, Image.Image] = OrderedDict()
        self._cache_pages = cache_pages
        self._pdf = None

    @property
    def available(self) -> bool:
        return self.path is not None and self.path.exists()

    def _render(self, page_no: int) -> Image.Image | None:
        if not self.available:
            return None
        suffix = self.path.suffix.lower()
        try:
            if suffix == ".pdf":
                import pypdfium2 as pdfium
                if self._pdf is None:
                    self._pdf = pdfium.PdfDocument(str(self.path))
                if not 1 <= page_no <= len(self._pdf):
                    return None
                page = self._pdf[page_no - 1]
                try:
                    return page.render(scale=self.dpi / 72).to_pil().convert("RGB")
                finally:
                    page.close()
            if suffix in IMAGE_SUFFIXES:
                with Image.open(self.path) as im:
                    frames = getattr(im, "n_frames", 1)
                    if page_no > frames:
                        return None
                    if frames > 1:
                        im.seek(page_no - 1)
                    return im.convert("RGB")
        except Exception as exc:
            log.warning("Could not render page %s of %s: %s", page_no, self.path.name, exc)
        return None

    def page_image(self, page_no: int) -> Image.Image | None:
        if page_no in self._cache:
            self._cache.move_to_end(page_no)
            return self._cache[page_no]
        img = self._render(page_no)
        if img is not None:
            self._cache[page_no] = img
            while len(self._cache) > self._cache_pages:
                self._cache.popitem(last=False)
        return img

    def crop(self, page_no: int, bbox, page_width: float, page_height: float,
             pad: float = 3.0) -> Image.Image | None:
        """Crop `bbox` (docling BoundingBox, page units) from the page image."""
        img = self.page_image(page_no)
        if img is None or not page_width or not page_height:
            return None
        try:
            box = bbox.to_top_left_origin(page_height=page_height)
        except Exception:
            return None
        sx, sy = img.width / page_width, img.height / page_height
        left = max(0, int((min(box.l, box.r) - pad) * sx))
        right = min(img.width, int((max(box.l, box.r) + pad) * sx))
        top = max(0, int((min(box.t, box.b) - pad) * sy))
        bottom = min(img.height, int((max(box.t, box.b) + pad) * sy))
        if right - left < 8 or bottom - top < 8:
            return None
        crop = img.crop((left, top, right, bottom))
        crop.info["dpi"] = (sx * 72.0, sy * 72.0)  # pixels per inch of the original page
        return crop

    def close(self) -> None:
        self._cache.clear()
        if self._pdf is not None:
            try:
                self._pdf.close()
            except Exception:
                pass
            self._pdf = None
