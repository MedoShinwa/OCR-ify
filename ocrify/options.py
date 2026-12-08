"""Conversion + layout options shared by the engine, renderer, CLI and web UI."""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from typing import Any

ENGINES = {
    "llama": "Granite Docling V2 500M via llama.cpp (Vulkan GPU or CPU)",
    "vlm": "Granite Docling V2 500M via PyTorch (CPU)",
    "fast": "Docling Fast (layout + OCR + tables)",
}


@dataclass
class JobOptions:
    # ---- engine -----------------------------------------------------------
    engine: str = "llama"            # "llama" | "vlm" | "fast"
    llama_device: str = "gpu"        # llama.cpp: "gpu" (Vulkan) | "cpu"
    llama_quant: str = "q8"          # llama.cpp model: "q8" (Q8_0) | "q4" (Q4_K_M)
    free_memory: bool = True         # unload models / stop llama-server after each conversion
    page_from: int | None = None     # 1-based, inclusive; None = first page
    page_to: int | None = None       # 1-based, inclusive; None = last page
    vlm_fine_route: bool = False     # let the 500M model take a closer look at dense pages
    vlm_dtype: str = "float32"       # "float32" (fastest on N100) | "bfloat16" (half the RAM)
    threads: int = 0                 # 0 = all logical cores
    force_ocr: bool = False          # fast engine: OCR the full page even if it has a text layer
    table_mode: str = "fast"         # fast engine: TableFormer "fast" | "accurate"

    # ---- outputs ----------------------------------------------------------
    make_full: bool = True           # printable A4 PDF with the full content
    make_summary: bool = False       # condensed A4 PDF (extractive summary)
    summary_ratio: float = 0.30      # share of body text kept in the summary
    export_md: bool = True
    export_html: bool = False
    export_json: bool = False

    # ---- A4 layout ---------------------------------------------------------
    title: str = ""                  # override the detected document title
    font_size: float = 10.5
    font_style: str = "sans"         # "sans" | "serif"
    columns: int = 1                 # 1 | 2
    margins: str = "normal"          # "narrow" | "normal" | "wide"
    justify: bool = True
    include_images: bool = True
    include_tables: bool = True
    keep_page_breaks: bool = False   # start every source page on a new A4 page
    toc: bool = True                 # table of contents + PDF bookmarks
    grayscale_images: bool = False   # ink saver

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "JobOptions":
        opts = cls()
        if not data:
            return opts
        known = {f.name: f for f in fields(cls)}
        for key, raw in data.items():
            if key not in known or raw is None or raw == "":
                continue
            current = getattr(opts, key)
            try:
                if isinstance(current, bool):
                    value = raw if isinstance(raw, bool) else str(raw).lower() in ("1", "true", "yes", "on")
                elif isinstance(current, int) and not isinstance(current, bool):
                    value = int(float(raw))
                elif isinstance(current, float):
                    value = float(raw)
                elif key in ("page_from", "page_to"):
                    value = int(float(raw))
                else:
                    value = str(raw)
            except (TypeError, ValueError):
                continue
            setattr(opts, key, value)
        return opts.normalized()

    def normalized(self) -> "JobOptions":
        if self.engine not in ENGINES:
            self.engine = "llama"
        if self.llama_device not in ("gpu", "cpu"):
            self.llama_device = "gpu"
        if self.llama_quant not in ("q8", "q4"):
            self.llama_quant = "q8"
        if self.vlm_dtype not in ("float32", "bfloat16"):
            self.vlm_dtype = "float32"
        if self.table_mode not in ("fast", "accurate"):
            self.table_mode = "fast"
        if self.font_style not in ("sans", "serif"):
            self.font_style = "sans"
        if self.margins not in ("narrow", "normal", "wide"):
            self.margins = "normal"
        self.columns = 2 if self.columns == 2 else 1
        self.font_size = min(14.0, max(8.0, self.font_size))
        self.summary_ratio = min(0.8, max(0.05, self.summary_ratio))
        self.threads = max(0, min(64, self.threads))
        for name in ("page_from", "page_to"):
            v = getattr(self, name)
            if v is not None and v < 1:
                setattr(self, name, None)
        if self.page_from and self.page_to and self.page_to < self.page_from:
            self.page_from, self.page_to = self.page_to, self.page_from
        if not (self.make_full or self.make_summary):
            self.make_full = True
        return self

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
