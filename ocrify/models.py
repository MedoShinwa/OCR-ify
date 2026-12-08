"""Model status and downloads.

Two ways models arrive on disk:
* Pre-downloaded with the "Download models" button / `python -m ocrify download-models`
  (or bundled by the GitHub build) into DATA_DIR/models. A marker file says the
  set is complete, and conversions then run fully offline from that folder.
* Otherwise Docling downloads what it needs on first use into the Hugging Face
  cache under DATA_DIR/hf-cache.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Callable

from . import settings

log = logging.getLogger("ocrify.models")

VLM_REPO = "ibm-granite/granite-docling-v2-500m"
VLM_PRESET = "granite_docling_v2_500m"
MARKERS = {"vlm": ".ocrify-vlm-ready", "fast": ".ocrify-fast-ready"}
APPROX_SIZE_MB = {"vlm": 1100, "fast": 450}


def is_ready(engine: str) -> bool:
    return (settings.MODELS_DIR / MARKERS[engine]).exists()


def artifacts_path_for(engine: str) -> Path | None:
    """Local model folder for an engine, or None to let Docling download on demand."""
    return settings.MODELS_DIR if is_ready(engine) else None


def _in_hf_cache(repo_id: str) -> bool:
    hf_home = Path(os.environ.get("HF_HOME") or settings.HF_CACHE_DIR)
    hub = hf_home / "hub" / f"models--{repo_id.replace('/', '--')}"
    return hub.is_dir() and any(hub.rglob("*.safetensors"))


def status() -> dict:
    vlm = "ready" if is_ready("vlm") else ("cached" if _in_hf_cache(VLM_REPO) else "missing")
    fast = "ready" if is_ready("fast") else "on-demand"
    from . import llama
    return {
        "llama": llama.status(),
        "vlm": {"state": vlm, "size_mb": APPROX_SIZE_MB["vlm"], "repo": VLM_REPO},
        "fast": {"state": fast, "size_mb": APPROX_SIZE_MB["fast"]},
        "models_dir": str(settings.MODELS_DIR),
    }


def dir_size_mb(path: Path) -> float:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total / 1e6


class DownloadMonitor:
    """Report how many MB have landed in a folder while a download runs."""

    def __init__(self, path: Path, report: Callable[[float], None], every: float = 1.5) -> None:
        self.path, self.report, self.every = path, report, every
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._start_mb = 0.0

    def __enter__(self):
        self._start_mb = dir_size_mb(self.path) if self.path.exists() else 0.0
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def _run(self):
        while not self._stop.wait(self.every):
            grown = (dir_size_mb(self.path) if self.path.exists() else 0.0) - self._start_mb
            if grown > 1:
                self.report(grown)

    def __exit__(self, *exc):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)


def download(engines: set[str], report: Callable[[str], None] = print) -> None:
    """Download model sets ("vlm", "fast") into DATA_DIR/models for offline use."""
    from docling.utils.model_downloader import download_models

    out = settings.MODELS_DIR
    out.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()

    def mb(grown: float) -> None:
        report(f"Downloading… {grown:,.0f} MB so far")

    with DownloadMonitor(out, mb):
        if "fast" in engines:
            report("Downloading layout, table and OCR models (about 450 MB)…")
            download_models(output_dir=out, progress=False, with_layout=True, with_tableformer=True,
                            with_form_field_classifier=True, with_code_formula=False,
                            with_picture_classifier=False, with_rapidocr=True)
            (out / MARKERS["fast"]).write_text("ok", encoding="utf-8")
        if "vlm" in engines:
            report("Downloading Granite Docling V2 500M (about 1.1 GB)…")
            download_models(output_dir=out, progress=False, with_layout=False, with_tableformer=False,
                            with_form_field_classifier=False, with_code_formula=False,
                            with_picture_classifier=False, with_rapidocr=False,
                            with_granite_docling_v2_500m=True)
            (out / MARKERS["vlm"]).write_text("ok", encoding="utf-8")
    report(f"Models ready in {out} ({time.monotonic() - started:,.0f} s)")
