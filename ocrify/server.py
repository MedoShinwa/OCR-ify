"""Local web server for the OCR-ify GUI (binds to 127.0.0.1 only)."""

from __future__ import annotations

import logging
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file

from . import APP_NAME, __version__, models, settings
from .engine import ENGINE_LABELS, SUPPORTED_SUFFIXES, ConversionError, count_pages
from .jobs import JobManager
from .options import JobOptions

log = logging.getLogger("ocrify.server")

MIME = {"full": "application/pdf", "summary": "application/pdf", "md": "text/markdown",
        "html": "text/html", "json": "application/json"}


def _safe_upload_name(name: str) -> str:
    """Keep non-Latin names readable (secure_filename would drop Arabic letters)."""
    base = Path(name).name.strip().replace("\x00", "")
    stem, suffix = os.path.splitext(base)
    stem = "".join(c for c in stem if c.isalnum() or c in " ._-").strip(" .") or "document"
    suffix = "".join(c for c in suffix if c.isascii() and c.isalnum())
    return stem[:100] + (f".{suffix.lower()}" if suffix else "")


def create_app(manager: JobManager | None = None, port: int = 7865) -> Flask:
    app = Flask(APP_NAME, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024 * 1024  # 1 GB uploads
    manager = manager or JobManager()
    token = secrets.token_urlsafe(24)
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}", "127.0.0.1", "localhost"}
    uploads_dir = settings.JOBS_DIR / "uploads"
    app.config["OCRIFY_TOKEN"] = token
    app.config["OCRIFY_MANAGER"] = manager

    # -- security: only this machine, only our own page --------------------------
    @app.before_request
    def _guard():
        if request.host not in allowed_hosts:  # DNS-rebinding protection
            abort(403)
        if request.path.startswith("/api/") and request.path != "/api/ping":
            sent = request.headers.get("X-OCRify-Token") or request.args.get("t")
            if not secrets.compare_digest(sent or "", token):
                abort(403)

    @app.after_request
    def _headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    # -- pages ------------------------------------------------------------------------
    @app.get("/")
    def index():
        html = (settings.STATIC_DIR / "index.html").read_text(encoding="utf-8")
        html = html.replace("{{TOKEN}}", token).replace("{{VERSION}}", __version__)
        return html, 200, {"Content-Type": "text/html; charset=utf-8"}

    @app.get("/static/<path:name>")
    def static_file(name: str):
        path = (settings.STATIC_DIR / name).resolve()
        if settings.STATIC_DIR.resolve() not in path.parents or not path.is_file():
            abort(404)
        return send_file(path, max_age=0)

    # -- api ----------------------------------------------------------------------------
    @app.get("/api/ping")
    def ping():
        return jsonify(app=APP_NAME, version=__version__)

    @app.get("/api/info")
    def info():
        return jsonify(
            app=APP_NAME, version=__version__, engines=ENGINE_LABELS, models=models.status(),
            output_dir=manager.prefs.output_dir, last_options=manager.prefs.last_options,
            defaults=JobOptions().to_dict(), cpu_threads=settings.cpu_threads(),
            data_dir=str(settings.DATA_DIR), platform=sys.platform)

    @app.get("/api/status")
    def status():
        job = manager.current
        return jsonify(memory=manager.engine.memory_mb(), loaded=manager.engine.loaded(),
                       busy=job is not None, job_id=job.id if job else "")

    @app.get("/api/llama/devices")
    def llama_devices():
        from . import llama
        devices = llama.list_devices(refresh=request.args.get("refresh") == "1")
        return jsonify(devices=[{"name": d.name, "description": d.description, "total_mb": d.total_mb,
                                 "free_mb": d.free_mb, "gpu": d.is_gpu} for d in devices],
                       server=str(llama.find_server() or ""))

    @app.post("/api/free-memory")
    def free_memory():
        if manager.busy():
            return jsonify(ok=False, error="A conversion is running."), 409
        manager.engine.release()
        return jsonify(ok=True, memory=manager.engine.memory_mb())

    @app.post("/api/upload")
    def upload():
        f = request.files.get("file")
        if f is None or not f.filename:
            return jsonify(error="No file received."), 400
        name = _safe_upload_name(f.filename)
        suffix = Path(name).suffix.lower()
        if suffix not in SUPPORTED_SUFFIXES:
            return jsonify(error=f"Unsupported file type '{suffix}'. Choose a PDF or an image "
                                 f"({', '.join(sorted(SUPPORTED_SUFFIXES))})."), 400
        folder = uploads_dir / uuid.uuid4().hex[:12]
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        f.save(path)
        try:
            pages = count_pages(path)
        except ConversionError as exc:
            shutil.rmtree(folder, ignore_errors=True)
            return jsonify(error=str(exc)), 400
        return jsonify(upload_id=folder.name, filename=name, pages=pages,
                       size=path.stat().st_size, kind="pdf" if suffix == ".pdf" else "image")

    def _upload_path(upload_id: str) -> Path | None:
        if not upload_id or not upload_id.isalnum():
            return None
        folder = uploads_dir / upload_id
        files = [p for p in folder.iterdir() if p.is_file()] if folder.is_dir() else []
        return files[0] if files else None

    @app.post("/api/jobs")
    def create_job():
        data = request.get_json(silent=True) or {}
        path = _upload_path(str(data.get("upload_id", "")))
        if path is None:
            return jsonify(error="The uploaded file is no longer available. Please choose it again."), 400
        opts = JobOptions.from_dict(data.get("options"))
        job = manager.submit_convert(path, path.name, opts)
        return jsonify(job=job.public())

    @app.get("/api/jobs")
    def list_jobs():
        return jsonify(jobs=[j.public() for j in manager.list()[:30]])

    @app.get("/api/jobs/<job_id>")
    def get_job(job_id: str):
        job = manager.get(job_id)
        if job is None:
            abort(404)
        return jsonify(job=job.public(with_log=True))

    @app.post("/api/jobs/<job_id>/cancel")
    def cancel_job(job_id: str):
        return jsonify(ok=manager.cancel(job_id))

    @app.post("/api/jobs/<job_id>/rerender")
    def rerender(job_id: str):
        data = request.get_json(silent=True) or {}
        job = manager.submit_rerender(job_id, JobOptions.from_dict(data.get("options")))
        if job is None:
            return jsonify(error="That conversion is no longer in memory. Convert the file again."), 400
        return jsonify(job=job.public())

    @app.get("/api/jobs/<job_id>/file/<kind>")
    def job_file(job_id: str, kind: str):
        job = manager.get(job_id)
        if job is None or kind not in job.outputs:
            abort(404)
        path = job.outputs[kind]
        if not path.is_file():
            abort(404)
        download = request.args.get("download") == "1"
        return send_file(path, mimetype=MIME.get(kind), as_attachment=download, download_name=path.name)

    @app.post("/api/open-folder")
    def open_folder():
        data = request.get_json(silent=True) or {}
        job = manager.get(str(data.get("job_id", "")))
        folder = job.out_dir if job and job.out_dir else Path(manager.prefs.output_dir)
        folder.mkdir(parents=True, exist_ok=True)
        try:
            if sys.platform == "win32":
                os.startfile(str(folder))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(folder)])
            else:
                subprocess.Popen(["xdg-open", str(folder)])
        except Exception as exc:
            return jsonify(ok=False, error=str(exc), path=str(folder))
        return jsonify(ok=True, path=str(folder))

    @app.post("/api/prefs")
    def prefs():
        data = request.get_json(silent=True) or {}
        out = str(data.get("output_dir", "")).strip()
        if out:
            path = Path(out).expanduser()
            try:
                path.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                return jsonify(error=f"Can't use that folder: {exc}"), 400
            manager.prefs.output_dir = str(path)
            settings.save_preferences(manager.prefs)
        return jsonify(output_dir=manager.prefs.output_dir)

    @app.post("/api/models/download")
    def download_models():
        data = request.get_json(silent=True) or {}
        engines = {e for e in data.get("engines", []) if e in ("llama", "vlm", "fast")} or {"llama"}
        job = manager.submit_download(engines)
        return jsonify(job=job.public())

    @app.post("/api/shutdown")
    def shutdown():
        def _exit():
            time.sleep(0.4)
            os._exit(0)
        threading.Thread(target=_exit, daemon=True).start()
        return jsonify(ok=True)

    @app.errorhandler(413)
    def too_large(_e):
        return jsonify(error="That file is larger than 1 GB."), 413

    return app
