"""Background job queue: one conversion at a time (the CPU is the bottleneck)."""

from __future__ import annotations

import collections
import logging
import queue
import shutil
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import models, settings
from .engine import ENGINE_LABELS, Cancelled, ConversionError, Engine
from .options import JobOptions
from .render import DocMeta, render_outputs, safe_file_stem

log = logging.getLogger("ocrify.jobs")


@dataclass
class Job:
    kind: str                                   # "convert" | "render" | "download"
    filename: str = ""
    input_path: Path | None = None
    opts: JobOptions = field(default_factory=JobOptions)
    engines: set[str] = field(default_factory=set)
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    state: str = "queued"                       # queued | running | done | error | cancelled
    message: str = "Waiting…"
    progress: float = 0.0
    pages_done: int = 0
    pages_total: int = 0
    created: float = field(default_factory=time.time)
    started: float | None = None
    finished: float | None = None
    first_page_at: float | None = None
    outputs: dict[str, Path] = field(default_factory=dict)
    out_pages: dict[str, int] = field(default_factory=dict)
    out_dir: Path | None = None
    title: str = ""
    warnings: list[str] = field(default_factory=list)
    error: str = ""
    log: collections.deque = field(default_factory=lambda: collections.deque(maxlen=400))
    cancel: threading.Event = field(default_factory=threading.Event)
    document: object | None = None              # DoclingDocument, kept for re-rendering
    total_pages: int = 0
    pages: list[int] = field(default_factory=list)
    parent_id: str = ""
    speed: str = ""                             # e.g. "41.2 s/page on Intel(R) UHD Graphics (Vulkan0)"

    def add_log(self, line: str) -> None:
        self.log.append(f"{time.strftime('%H:%M:%S')}  {line}")

    def eta_seconds(self) -> float | None:
        if self.state != "running" or not self.first_page_at or self.pages_done <= 0:
            return None
        per_page = (time.time() - self.first_page_at) / self.pages_done
        return max(0.0, per_page * (self.pages_total - self.pages_done))

    def public(self, with_log: bool = False) -> dict:
        now = time.time()
        data = {
            "id": self.id, "kind": self.kind, "filename": self.filename, "state": self.state,
            "message": self.message, "progress": round(self.progress, 4),
            "pages_done": self.pages_done, "pages_total": self.pages_total,
            "elapsed": round(((self.finished or now) - self.started), 1) if self.started else 0,
            "eta": round(e) if (e := self.eta_seconds()) is not None else None,
            "outputs": {k: p.name for k, p in self.outputs.items()},
            "out_pages": self.out_pages, "out_dir": str(self.out_dir) if self.out_dir else "",
            "title": self.title, "warnings": self.warnings, "error": self.error,
            "engine": self.opts.engine if self.kind != "download" else "",
            "created": self.created,
            "can_rerender": self.document is not None and self.input_path is not None,
            "parent_id": self.parent_id,
            "speed": self.speed,
        }
        if with_log:
            data["log"] = list(self.log)
        return data


class _JobLogHandler(logging.Handler):
    """Mirror interesting log records into the running job's log."""

    def __init__(self, manager: "JobManager") -> None:
        super().__init__(level=logging.INFO)
        self.manager = manager

    def emit(self, record: logging.LogRecord) -> None:
        job = self.manager.current
        if job is None or not record.name.startswith(("docling", "ocrify", "transformers")):
            return
        try:
            msg = record.getMessage()
        except Exception:
            return
        if len(msg) > 300:
            msg = msg[:300] + "…"
        job.add_log(msg)


class JobManager:
    def __init__(self, engine: Engine | None = None) -> None:
        self.engine = engine or Engine()
        self.jobs: dict[str, Job] = {}
        self.current: Job | None = None
        self._queue: queue.Queue[Job] = queue.Queue()
        self._lock = threading.Lock()
        self.prefs = settings.load_preferences()
        logging.getLogger().addHandler(_JobLogHandler(self))
        self._worker = threading.Thread(target=self._work, name="ocrify-worker", daemon=True)
        self._worker.start()

    # -- public API ---------------------------------------------------------------
    def submit_convert(self, input_path: Path, filename: str, opts: JobOptions) -> Job:
        job = Job(kind="convert", filename=filename, input_path=input_path, opts=opts)
        job.add_log(f"Queued {filename} with {ENGINE_LABELS[opts.engine]}")
        self.prefs.last_options = opts.to_dict()
        settings.save_preferences(self.prefs)
        return self._enqueue(job)

    def submit_rerender(self, job_id: str, opts: JobOptions) -> Job | None:
        """Lay an already-converted document out again with new options (no model run)."""
        src = self.jobs.get(job_id)
        if src is None or src.document is None:
            return None
        opts.engine = src.opts.engine
        job = Job(kind="render", filename=src.filename, input_path=src.input_path, opts=opts,
                  document=src.document, total_pages=src.total_pages, pages=list(src.pages),
                  parent_id=src.parent_id or src.id)
        job.add_log(f"Re-rendering {src.filename} with new layout options")
        self.prefs.last_options = opts.to_dict()
        settings.save_preferences(self.prefs)
        return self._enqueue(job)

    def submit_download(self, engines: set[str]) -> Job:
        job = Job(kind="download", filename="Model download", engines=engines)
        return self._enqueue(job)

    def _enqueue(self, job: Job) -> Job:
        with self._lock:
            self.jobs[job.id] = job
        self._queue.put(job)
        return job

    def get(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)

    def list(self) -> list[Job]:
        return sorted(self.jobs.values(), key=lambda j: j.created, reverse=True)

    def cancel(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if job is None or job.state not in ("queued", "running"):
            return False
        job.cancel.set()
        if job.state == "queued":
            job.state, job.message = "cancelled", "Cancelled"
        else:
            job.message = "Cancelling after the current page…"
        return True

    def busy(self) -> bool:
        return self.current is not None or not self._queue.empty()

    # -- worker -------------------------------------------------------------------
    def _work(self) -> None:
        while True:
            job = self._queue.get()
            if job.cancel.is_set():
                continue
            self.current = job
            job.state, job.started = "running", time.time()
            final = "done"
            try:
                if job.kind == "download":
                    self._run_download(job)
                elif job.kind == "render":
                    self._render(job)
                else:
                    self._run_convert(job)
            except Cancelled:
                final, job.message = "cancelled", "Cancelled"
                job.add_log("Cancelled by user")
            except ConversionError as exc:
                final, job.error, job.message = "error", str(exc), "Failed"
                job.add_log(f"Error: {exc}")
            except MemoryError:
                final, job.message = "error", "Failed"
                job.error = ("Ran out of memory. Try the 4-bit llama.cpp model, the Fast engine, "
                             "or fewer pages at a time.")
                self.engine.release()
            except Exception as exc:  # unexpected: keep the app alive and show details
                final, job.message = "error", "Failed"
                job.error = f"{type(exc).__name__}: {exc}"
                job.add_log(traceback.format_exc(limit=6))
                log.exception("Job %s failed", job.id)
            finally:
                try:
                    if job.kind == "convert" and job.opts.free_memory and self.engine.loaded():
                        self.engine.release()
                        job.add_log("Freed the model memory (Advanced \u2192 'Free memory after each conversion')")
                except Exception:
                    log.exception("Could not free the model memory")
                job.finished = time.time()
                if final == "done":
                    job.progress = 1.0
                job.state = final       # set last: the UI treats it as "all finished"
                self.current = None
                self._prune()

    def _run_download(self, job: Job) -> None:
        def report(msg: str) -> None:
            job.message = msg
            job.add_log(msg)
        self.engine.release()
        torch_sets = {e for e in job.engines if e in ("vlm", "fast")}
        if torch_sets:
            models.download(torch_sets, report)
        if "llama" in job.engines:
            from . import llama
            llama.download_models({"q8", "q4"}, report)
        job.message = "Models downloaded"

    def _run_convert(self, job: Job) -> None:
        opts = job.opts
        assert job.input_path is not None

        def on_progress(msg: str, done: int, total: int) -> None:
            if job.cancel.is_set():
                job.message = "Cancelling after the current page…"
            else:
                job.message = msg
            if done > 0 and job.first_page_at is None:
                job.first_page_at = time.time()
            job.pages_done, job.pages_total = done, total
            job.progress = 0.04 + 0.86 * (done / total if total else 0)
            if msg and (not job.log or not job.log[-1].endswith(msg)):
                job.add_log(msg)

        job.message = "Starting…"
        res = self.engine.convert(job.input_path, opts, on_progress, job.cancel)
        job.warnings.extend(res.warnings)
        per_page = res.seconds / max(1, len(res.pages))
        where = ""
        if opts.engine == "llama" and self.engine.llama is not None:
            where = f" on {self.engine.llama.device_label}"
        job.speed = f"{per_page:,.1f} s/page{where}"
        job.add_log(f"Converted {len(res.pages)} page(s) in {res.seconds:,.0f} s ({job.speed})")
        mem = self.engine.memory_mb()
        job.add_log(f"Memory in use: OCR-ify {mem['app']:,} MB"
                    + (f" + llama-server {mem['llama']:,} MB" if mem["llama"] else ""))
        if job.cancel.is_set():
            raise Cancelled()
        job.document, job.total_pages, job.pages = res.document, res.total_pages, res.pages
        self._render(job)

    def _render(self, job: Job) -> None:
        opts = job.opts
        job.progress = max(job.progress, 0.9)

        def render_progress(msg: str) -> None:
            job.message = msg
            job.add_log(msg)
            job.progress = min(0.99, job.progress + 0.02)

        base = Path(job.filename).stem
        out_root = Path(self.prefs.output_dir or settings.default_output_dir())
        meta = DocMeta(title="", source_name=job.filename, total_pages=job.total_pages,
                       pages_converted=job.pages, engine_label=ENGINE_LABELS[opts.engine])
        out_dir = out_root / safe_file_stem(base)
        for attempt in range(1, 50):
            try:
                result = render_outputs(job.document, source_path=job.input_path, meta=meta, opts=opts,
                                        out_dir=out_dir, base_name=job.filename, progress=render_progress)
                break
            except PermissionError:
                # a previous result is open in a PDF viewer: write next to it instead
                out_dir = out_root / f"{safe_file_stem(base)} ({attempt + 1})"
                job.add_log(f"Output in use; writing to {out_dir.name}")
        else:  # pragma: no cover
            raise ConversionError("Could not write the output files.")
        job.outputs, job.out_pages, job.out_dir, job.title = result.files, result.pages, out_dir, result.title
        parts = [f"{'summary' if kind == 'summary' else 'printable'}: {n} page(s)"
                 for kind, n in result.pages.items()]
        job.message = "Done – " + ", ".join(parts) if parts else "Done"
        job.add_log(f"Saved to {out_dir}")

    KEEP_DOCUMENTS = 3

    def _prune(self) -> None:
        """Keep the converted documents (and uploads) of the last few jobs for re-rendering."""
        keep: set[int] = set()
        uploads_in_use: set[Path] = set()
        for job in self.list():
            if job.document is None:
                continue
            key = id(job.document)
            if key in keep or len(keep) < self.KEEP_DOCUMENTS:
                keep.add(key)
                if job.input_path is not None:
                    uploads_in_use.add(job.input_path)
            else:
                job.document = None
        for job in self.jobs.values():
            if job.state in ("queued", "running") and job.input_path is not None:
                uploads_in_use.add(job.input_path)
        uploads = settings.JOBS_DIR / "uploads"
        if uploads.is_dir():
            for folder in uploads.iterdir():
                if folder.is_dir() and not any(p.parent == folder for p in uploads_in_use):
                    if time.time() - folder.stat().st_mtime > 600:  # leave fresh uploads alone
                        shutil.rmtree(folder, ignore_errors=True)
