"""Docling conversion: Granite Docling V2 500M (VLM) or the fast standard pipeline.

Documents are converted in small page chunks so the UI gets live progress
and a Cancel button takes effect between chunks. The loaded converter (and
its models) is cached and reused until the engine settings change.
"""

from __future__ import annotations

import gc
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import models, settings
from .options import JobOptions

log = logging.getLogger("ocrify.engine")

PDF_SUFFIXES = {".pdf"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}
SUPPORTED_SUFFIXES = PDF_SUFFIXES | IMAGE_SUFFIXES

ENGINE_LABELS = {
    "llama": "Granite Docling V2 500M (llama.cpp)",
    "vlm": "Granite Docling V2 500M (PyTorch)",
    "fast": "Docling layout + TableFormer + RapidOCR",
}

# (message, pages done, pages total)
ProgressFn = Callable[[str, int, int], None]


class Cancelled(Exception):
    pass


class ConversionError(Exception):
    pass


def count_pages(path: Path) -> int:
    suffix = path.suffix.lower()
    if suffix in PDF_SUFFIXES:
        import pypdfium2 as pdfium
        try:
            pdf = pdfium.PdfDocument(str(path))
        except Exception as exc:
            raise ConversionError(f"This PDF can't be opened ({exc}). Is it password-protected or damaged?")
        try:
            return len(pdf)
        finally:
            pdf.close()
    if suffix in IMAGE_SUFFIXES:
        from PIL import Image
        try:
            with Image.open(path) as im:
                return int(getattr(im, "n_frames", 1) or 1)
        except Exception as exc:
            raise ConversionError(f"This image can't be opened ({exc}).")
    raise ConversionError(f"Unsupported file type: {suffix or 'unknown'}")


def concatenate_keep_pages(docs):
    """DoclingDocument.concatenate() renumbers pages 1..N; put the source page numbers back
    (figures and formulas are cropped from the original pages by number)."""
    from docling_core.types.doc import ContentLayer, DoclingDocument
    from docling_core.types.doc.document import DocItem

    originals = [no for d in docs for no in sorted(d.pages)]
    merged = DoclingDocument.concatenate(docs)
    current = sorted(merged.pages)
    if len(current) != len(originals) or current == originals:
        return merged
    mapping = dict(zip(current, originals))
    merged.pages = {mapping[no]: page for no, page in merged.pages.items()}
    for no, page in merged.pages.items():
        page.page_no = no
    for item, _level in merged.iterate_items(traverse_pictures=True,
                                              included_content_layers=set(ContentLayer)):
        if isinstance(item, DocItem):
            for prov in item.prov:
                prov.page_no = mapping.get(prov.page_no, prov.page_no)
        graph = getattr(item, "graph", None)  # key-value / form items
        for cell in getattr(graph, "cells", None) or []:
            if getattr(cell, "prov", None) is not None:
                cell.prov.page_no = mapping.get(cell.prov.page_no, cell.prov.page_no)
    return merged


@dataclass
class EngineResult:
    document: object                       # DoclingDocument
    pages: list[int]
    total_pages: int
    seconds: float
    warnings: list[str] = field(default_factory=list)


class Engine:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._key: tuple | None = None
        self._converter = None
        self.llama = None  # LlamaServer while the llama.cpp engine is loaded

    # -- converter construction ---------------------------------------------------
    def _key_for(self, opts: JobOptions) -> tuple:
        threads = opts.threads or settings.cpu_threads()
        if opts.engine == "llama":
            return ("llama", self.llama.port if self.llama else 0, self.llama.cfg.key() if self.llama else ())
        if opts.engine == "vlm":
            return ("vlm", opts.vlm_fine_route, opts.vlm_dtype, threads, str(models.artifacts_path_for("vlm")))
        return ("fast", opts.force_ocr, opts.table_mode, threads, str(models.artifacts_path_for("fast")))

    def release(self) -> None:
        """Drop every loaded model and stop llama-server, giving the RAM back."""
        with self._lock:
            self._release_converter()
            self._stop_llama()

    def loaded(self) -> bool:
        return self._converter is not None or (self.llama is not None and self.llama.running())

    def memory_mb(self) -> dict:
        """Resident memory of OCR-ify itself and of its llama-server, in MB."""
        app = 0.0
        try:
            import psutil
            app = psutil.Process().memory_info().rss / 1e6
        except Exception:
            pass
        server = self.llama.memory_mb() if self.llama is not None else 0.0
        return {"app": round(app), "llama": round(server), "total": round(app + server)}

    def _stop_llama(self) -> None:
        if self.llama is not None:
            self.llama.stop()
            self.llama = None

    def _release_converter(self) -> None:
        self._converter = None
        self._key = None
        gc.collect()
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass

    def _build(self, opts: JobOptions):
        from docling.datamodel.accelerator_options import AcceleratorOptions
        from docling.datamodel.base_models import InputFormat
        from docling.document_converter import DocumentConverter, ImageFormatOption, PdfFormatOption

        threads = opts.threads or settings.cpu_threads()
        try:
            import torch
            torch.set_num_threads(threads)
        except Exception:
            pass
        accel = AcceleratorOptions(num_threads=threads)

        if opts.engine == "llama":
            from docling.datamodel.pipeline_options import VlmConvertOptions, VlmPipelineOptions
            from docling.datamodel.vlm_engine_options import ApiVlmEngineOptions
            from docling.models.inference_engines.vlm.base import VlmEngineType
            from docling.pipeline.vlm_pipeline import VlmPipeline

            from .llama import REQUEST_TIMEOUT

            assert self.llama is not None and self.llama.running()
            api = ApiVlmEngineOptions(
                engine_type=VlmEngineType.API,
                url=self.llama.chat_url,
                timeout=REQUEST_TIMEOUT,
                concurrency=1,
                # llama-server deletes a matched stop string from its reply, but Docling
                # needs the closing </doclang>: let the model's end-of-text token stop it.
                params={"stop": [], "cache_prompt": False},
            )
            vlm = VlmConvertOptions.from_preset(models.VLM_PRESET, engine_options=api)
            pipe = VlmPipelineOptions(
                vlm_options=vlm,
                enable_remote_services=True,    # "remote" = our own llama-server on 127.0.0.1
                accelerator_options=accel,
                generate_page_images=True,
                generate_picture_images=True,
                images_scale=2.0,
            )
            fmt = {
                InputFormat.PDF: PdfFormatOption(pipeline_cls=VlmPipeline, pipeline_options=pipe),
                InputFormat.IMAGE: ImageFormatOption(pipeline_cls=VlmPipeline, pipeline_options=pipe),
            }
        elif opts.engine == "vlm":
            from docling.datamodel.pipeline_options import VlmConvertOptions, VlmPipelineOptions
            from docling.datamodel.vlm_engine_options import TransformersVlmEngineOptions
            from docling.pipeline.vlm_pipeline import VlmPipeline

            # float32 is the fast path on CPUs without native bfloat16 (e.g. Intel N100).
            engine_opts = TransformersVlmEngineOptions(torch_dtype=opts.vlm_dtype, compile_model=False)
            vlm = VlmConvertOptions.from_preset(models.VLM_PRESET, engine_options=engine_opts)
            if opts.vlm_fine_route:
                spec = vlm.model_spec.model_copy(deep=True)
                extra = dict(spec.extra_generation_config)
                kwargs = dict(extra.get("extra_processor_kwargs", {}))
                kwargs["fine_route"] = "auto"  # model's density router picks the detailed path per page
                extra["extra_processor_kwargs"] = kwargs
                spec.extra_generation_config = extra
                vlm.model_spec = spec
            pipe = VlmPipelineOptions(
                vlm_options=vlm,
                accelerator_options=accel,
                artifacts_path=models.artifacts_path_for("vlm"),
                generate_page_images=True,      # the VLM reads page images
                generate_picture_images=True,   # keep figure crops for the printout
                images_scale=2.0,
            )
            fmt = {
                InputFormat.PDF: PdfFormatOption(pipeline_cls=VlmPipeline, pipeline_options=pipe),
                InputFormat.IMAGE: ImageFormatOption(pipeline_cls=VlmPipeline, pipeline_options=pipe),
            }
        else:
            from docling.datamodel.pipeline_options import (
                HeadingHierarchyOptions,
                OcrAutoOptions,
                OcrMode,
                PdfPipelineOptions,
                TableFormerMode,
                TableStructureOptions,
            )

            pipe = PdfPipelineOptions(
                accelerator_options=accel,
                artifacts_path=models.artifacts_path_for("fast"),
                do_ocr=True,
                ocr_options=OcrAutoOptions(mode=OcrMode.FULL_PAGE if opts.force_ocr else OcrMode.DEFAULT),
                do_table_structure=True,
                table_structure_options=TableStructureOptions(
                    mode=TableFormerMode.ACCURATE if opts.table_mode == "accurate" else TableFormerMode.FAST,
                    do_cell_matching=True),
                generate_picture_images=True,
                images_scale=2.0,
            )
            try:
                pipe.heading_hierarchy_options = HeadingHierarchyOptions(enabled=True)
            except Exception:  # older docling: keep flat headings
                pass
            fmt = {
                InputFormat.PDF: PdfFormatOption(pipeline_options=pipe),
                InputFormat.IMAGE: ImageFormatOption(pipeline_options=pipe),
            }
        return DocumentConverter(allowed_formats=[InputFormat.PDF, InputFormat.IMAGE], format_options=fmt)

    def _ensure_llama(self, opts: JobOptions, progress: ProgressFn, total: int,
                      cancel: threading.Event) -> None:
        from .llama import LlamaError, LlamaServer, ServerConfig, find_server, model_files

        exe = find_server()
        if exe is None:
            raise ConversionError(
                "llama-server was not found. Use the Windows build from GitHub (it ships llama.cpp in "
                "its 'llama' folder), set OCRIFY_LLAMA_SERVER to a llama-server that supports "
                "Granite Docling V2, or pick another engine.")
        text, mmproj = model_files(opts.llama_quant)
        if text is None or mmproj is None:
            raise ConversionError(
                "The Granite Docling V2 500M GGUF files are missing. Click Advanced \u2192 "
                "'Download llama.cpp model', or use the Windows build from GitHub (it includes them).")
        cfg = ServerConfig(exe=exe, text_model=text, mmproj=mmproj, device=opts.llama_device,
                           threads=opts.threads)
        if self.llama is not None and (self.llama.cfg.key() != cfg.key() or not self.llama.running()):
            self._release_converter()
            self._stop_llama()
        if self.llama is None:
            self._release_converter()
            server = LlamaServer(cfg)
            try:
                server.start(progress=lambda m: progress(m, 0, total), cancel=cancel)
            except LlamaError as exc:
                raise ConversionError(str(exc)) from exc
            if cancel.is_set():
                server.stop()
                raise Cancelled()
            self.llama = server

    def _converter_for(self, opts: JobOptions):
        if opts.engine != "llama":
            self._stop_llama()  # switching away from llama.cpp: free its memory
        key = self._key_for(opts)
        if key != self._key:
            self._release_converter()
            log.info("Building converter %s", key)
            self._converter = self._build(opts)
            self._key = key
        return self._converter

    # -- conversion --------------------------------------------------------------
    def convert(self, path: Path, opts: JobOptions, progress: ProgressFn,
                cancel: threading.Event) -> EngineResult:
        from docling.datamodel.base_models import ConversionStatus, InputFormat
        from docling.datamodel.progress import ConversionProgressKind

        path = Path(path)
        total = count_pages(path)
        first = max(1, opts.page_from or 1)
        last = min(total, opts.page_to or total)
        if first > total:
            raise ConversionError(f"The file has {total} page(s); page {first} doesn't exist.")
        pages = list(range(first, last + 1))
        chunk = 4 if opts.engine == "fast" else 1  # page by page for the vision models: live progress + cancel
        fmt = InputFormat.PDF if path.suffix.lower() in PDF_SUFFIXES else InputFormat.IMAGE

        with self._lock:
            started = time.monotonic()
            needs_download = (opts.engine == "vlm" and models.status()["vlm"]["state"] == "missing")
            progress("Loading the model…" if not needs_download else
                     "First run: downloading Granite Docling V2 500M (about 1.1 GB)…", 0, len(pages))
            if opts.engine == "llama":
                needs_download = False
                self._ensure_llama(opts, progress, len(pages), cancel)
            converter = self._converter_for(opts)
            monitor_dir = Path(os.environ.get("HF_HOME") or settings.HF_CACHE_DIR) if needs_download else None
            if monitor_dir is not None:
                with models.DownloadMonitor(monitor_dir, lambda mb: progress(
                        f"First run: downloading the model… {mb:,.0f} MB", 0, len(pages))):
                    converter.initialize_pipeline(fmt)
            else:
                converter.initialize_pipeline(fmt)

            docs, warnings, done = [], [], 0
            for i in range(0, len(pages), chunk):
                if cancel.is_set():
                    raise Cancelled()
                sub = pages[i:i + chunk]
                label = f"page {sub[0]}" if len(sub) == 1 else f"pages {sub[0]}–{sub[-1]}"
                progress(f"Reading {label} of {total}…", done, len(pages))

                def on_event(ev, _done=done, _label=label):
                    if ev.kind == ConversionProgressKind.PAGE_COMPLETED:
                        progress(f"Reading {_label} of {total}…", _done + ev.completed_pages, len(pages))

                res = converter.convert(str(path), page_range=(sub[0], sub[-1]), raises_on_error=False,
                                        progress_callback=on_event)
                if res.status in (ConversionStatus.SUCCESS, ConversionStatus.PARTIAL_SUCCESS) and res.document:
                    doc = res.document
                    for page in doc.pages.values():   # page images are big; we re-render on demand
                        page.image = None
                    docs.append(doc)
                    if res.status == ConversionStatus.PARTIAL_SUCCESS:
                        warnings.append(f"{label.capitalize()}: converted with some errors.")
                else:
                    msgs = "; ".join(getattr(e, "error_message", str(e)) for e in (res.errors or [])) or str(res.status)
                    warnings.append(f"{label.capitalize()} failed: {msgs}")
                    log.warning("%s failed: %s", label, msgs)
                done += len(sub)
                progress(f"Read {done} of {len(pages)} page(s)", done, len(pages))

            if not docs:
                hint = ""
                if opts.engine == "llama" and self.llama is not None:
                    hint = "\n\nllama-server log:\n" + self.llama.log_tail(10)
                raise ConversionError("No page could be converted. " + " ".join(warnings[:3]) + hint)
            document = docs[0] if len(docs) == 1 else concatenate_keep_pages(docs)
            document.name = path.stem
            return EngineResult(document=document, pages=pages, total_pages=total,
                                seconds=time.monotonic() - started, warnings=warnings)
