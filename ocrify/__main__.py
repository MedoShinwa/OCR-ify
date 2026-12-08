"""OCR-ify entry point.

    python -m ocrify                      start the GUI (local web app)
    python -m ocrify convert FILE ...     convert from the command line
    python -m ocrify download-models      fetch models for offline use
    python -m ocrify selftest             check the install without any model
"""

from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

from . import APP_NAME, __version__, settings

DEFAULT_PORT = 7865


def _fix_std_streams() -> None:
    """pythonw.exe has no console: give libraries (tqdm, print) somewhere to write."""
    if sys.stdout is None or sys.stderr is None:
        sink = open(settings.LOG_DIR / "console.log", "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = sink
        if sys.stderr is None:
            sys.stderr = sink


def _setup_logging(verbose: bool = False) -> None:
    settings.LOG_DIR.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    fh = logging.handlers.RotatingFileHandler(settings.LOG_DIR / "ocrify.log", maxBytes=2_000_000,
                                              backupCount=2, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    if sys.stderr is not None and getattr(sys.stderr, "isatty", lambda: False)():
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)
    for noisy in ("werkzeug", "waitress", "urllib3", "httpx", "PIL", "fontTools", "filelock"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

def _already_running(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=1.5) as r:
            return json.loads(r.read().decode()).get("app") == APP_NAME
    except Exception:
        return False


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _pick_port(preferred: int) -> int:
    for port in [preferred, *range(preferred + 1, preferred + 30)]:
        if _port_free(port):
            return port
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def open_ui(url: str, app_window: bool = True) -> None:
    """Open the GUI: a chromeless Edge/Chrome app window if possible, else the browser."""
    if app_window:
        candidates = []
        if sys.platform == "win32":
            for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"),
                         os.environ.get("LOCALAPPDATA")):
                if base:
                    candidates += [Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                                   Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe"]
        for exe in candidates:
            if exe.is_file():
                try:
                    subprocess.Popen([str(exe), f"--app={url}", "--window-size=1320,900"],
                                     close_fds=True)
                    return
                except OSError:
                    pass
    webbrowser.open(url)


def run_gui(args) -> int:
    if _already_running(args.port):
        url = f"http://127.0.0.1:{args.port}/"
        print(f"{APP_NAME} is already running at {url}")
        if not args.no_browser:
            open_ui(url, not args.browser)
        return 0
    port = _pick_port(args.port)
    from waitress import create_server

    from .server import create_app
    app = create_app(port=port)
    url = f"http://127.0.0.1:{port}/"
    server = create_server(app, host="127.0.0.1", port=port, threads=8,
                           max_request_body_size=1024 * 1024 * 1024 + 4096)
    logging.getLogger("ocrify").info("%s %s listening on %s", APP_NAME, __version__, url)
    print(f"{APP_NAME} {__version__} is running at {url}  (close this window or use Quit to stop)")
    if not args.no_browser:
        threading.Timer(0.6, open_ui, args=(url, not args.browser)).start()
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    return 0


# ---------------------------------------------------------------------------
# CLI commands
# ---------------------------------------------------------------------------

def run_convert(args) -> int:
    from .engine import ENGINE_LABELS, Engine
    from .options import JobOptions
    from .render import DocMeta, render_outputs

    src = Path(args.input).expanduser().resolve()
    if not src.is_file():
        print(f"File not found: {src}", file=sys.stderr)
        return 2
    if args.llama_server:
        os.environ["OCRIFY_LLAMA_SERVER"] = str(Path(args.llama_server).expanduser().resolve())
    if args.gguf_dir:
        os.environ["OCRIFY_GGUF_DIR"] = str(Path(args.gguf_dir).expanduser().resolve())
    opts = JobOptions.from_dict({
        "engine": args.engine, "page_from": args.pages_from, "page_to": args.pages_to,
        "llama_device": args.device, "llama_quant": args.quant,
        "make_full": not args.summary_only, "make_summary": args.summary or args.summary_only,
        "summary_ratio": args.summary_ratio, "columns": args.columns, "font_size": args.font_size,
        "font_style": args.font_style, "export_md": args.markdown, "export_html": args.html,
        "export_json": args.json, "vlm_fine_route": args.high_detail, "force_ocr": args.force_ocr,
        "threads": args.threads, "toc": not args.no_toc, "include_images": not args.no_images,
        "grayscale_images": args.grayscale,
    })
    out_dir = Path(args.output).expanduser().resolve() if args.output else src.parent
    last = [0.0]

    def progress(msg: str, done: int, total: int) -> None:
        now = time.monotonic()
        if now - last[0] > 0.5 or done == total:
            print(f"[{done}/{total}] {msg}", flush=True)
            last[0] = now

    engine = Engine()
    try:
        res = engine.convert(src, opts, progress, threading.Event())
        if engine.llama is not None:
            print(f"llama.cpp ran on: {engine.llama.device_label}")
        per_page = res.seconds / max(1, len(res.pages))
        print(f"Converted {len(res.pages)} page(s) in {res.seconds:,.1f} s ({per_page:,.1f} s/page); "
              f"memory: {engine.memory_mb()}")
    finally:
        engine.release()
    for w in res.warnings:
        print("warning:", w)
    meta = DocMeta(title="", source_name=src.name, total_pages=res.total_pages,
                   pages_converted=res.pages, engine_label=ENGINE_LABELS[opts.engine])
    result = render_outputs(res.document, source_path=src, meta=meta, opts=opts, out_dir=out_dir,
                            base_name=src.name, progress=lambda m: print(m, flush=True))
    for kind, path in result.files.items():
        extra = f" ({result.pages[kind]} A4 pages)" if kind in result.pages else ""
        print(f"{kind:8s} {path}{extra}")
    return 0


def run_download(args) -> int:
    from . import models
    report = lambda m: print(m, flush=True)  # noqa: E731
    nothing = not (args.llama or args.vlm or args.fast)
    if args.llama or args.all or nothing:
        from . import llama
        llama.download_models({"q8", "q4"}, report)
    torch_sets = ({"vlm"} if args.vlm or args.all else set()) | ({"fast"} if args.fast or args.all else set())
    if torch_sets:
        models.download(torch_sets, report)
    return 0


def run_selftest(args) -> int:
    from .options import JobOptions
    from .render import DocMeta, render_outputs
    from .sample import build_sample_document

    out_dir = Path(args.output).expanduser().resolve() if args.output else settings.DATA_DIR / "selftest"
    print(f"{APP_NAME} {__version__} self-test (Python {sys.version.split()[0]}, data in {settings.DATA_DIR})")
    import docling  # noqa: F401  (import checks: these must load in the bundle)
    import docling_core  # noqa: F401
    import torch
    import transformers
    from importlib.metadata import version
    print(f"  docling {version('docling')}, docling-core {version('docling-core')}, "
          f"transformers {transformers.__version__}, torch {torch.__version__}, threads {torch.get_num_threads()}")
    from docling.datamodel.pipeline_options import VlmConvertOptions

    from .models import VLM_PRESET, status
    VlmConvertOptions.from_preset(VLM_PRESET)  # the 500M preset must exist in this docling
    print(f"  preset '{VLM_PRESET}' found; models: {json.dumps(status())}")
    from . import llama
    exe = llama.find_server()
    if exe is not None:
        devices = llama.list_devices(exe)
        print(f"  llama-server: {exe}")
        print("  llama.cpp devices: " + (", ".join(f"{d.name} = {d.description}" for d in devices) or "CPU only"))
    else:
        print("  llama-server: not found (the llama.cpp engine needs it; see README)")
    opts = JobOptions(make_full=True, make_summary=True, export_md=True, export_html=True)
    result = render_outputs(build_sample_document(), source_path=None,
                            meta=DocMeta(title="", source_name="sample", total_pages=1,
                                         pages_converted=[1], engine_label="self-test"),
                            opts=opts, out_dir=out_dir, base_name="OCR-ify self-test")
    for kind, path in result.files.items():
        assert path.is_file() and path.stat().st_size > 0, f"{kind} missing"
        print(f"  ok  {kind:8s} {path}")
    assert result.pages.get("full", 0) >= 1 and result.pages.get("summary", 0) >= 1
    print("Self-test passed.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ocrify", description=f"{APP_NAME} {__version__}")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--threads", type=int, default=0, help="CPU threads (default: all)")
    sub = parser.add_subparsers(dest="cmd")

    g = sub.add_parser("gui", help="start the GUI (default)")
    for p in (parser, g):
        p.add_argument("--port", type=int, default=DEFAULT_PORT)
        p.add_argument("--no-browser", action="store_true", help="don't open a window")
        p.add_argument("--browser", action="store_true", help="use the default browser, not an app window")

    c = sub.add_parser("convert", help="convert a PDF or image from the command line")
    c.add_argument("input")
    c.add_argument("-o", "--output", help="output folder (default: next to the input)")
    c.add_argument("--engine", choices=["llama", "vlm", "fast"], default="llama",
                   help="llama = Granite Docling V2 500M on llama.cpp (default), vlm = same model on PyTorch")
    c.add_argument("--device", choices=["gpu", "cpu"], default="gpu", help="llama.cpp: Vulkan GPU or CPU")
    c.add_argument("--quant", choices=["q8", "q4"], default="q8", help="llama.cpp model: 8-bit or 4-bit")
    c.add_argument("--llama-server", help="path to a llama-server that supports Granite Docling V2")
    c.add_argument("--gguf-dir", help="folder with the Granite Docling V2 500M GGUF files")
    c.add_argument("--from", dest="pages_from", type=int)
    c.add_argument("--to", dest="pages_to", type=int)
    c.add_argument("--summary", action="store_true", help="also write a summary PDF")
    c.add_argument("--summary-only", action="store_true")
    c.add_argument("--summary-ratio", type=float, default=0.3)
    c.add_argument("--columns", type=int, choices=[1, 2], default=1)
    c.add_argument("--font-size", type=float, default=10.5)
    c.add_argument("--font-style", choices=["sans", "serif"], default="sans")
    c.add_argument("--markdown", action="store_true")
    c.add_argument("--html", action="store_true")
    c.add_argument("--json", action="store_true")
    c.add_argument("--high-detail", action="store_true", help="VLM: closer look at dense pages")
    c.add_argument("--force-ocr", action="store_true", help="fast engine: OCR every page")
    c.add_argument("--no-toc", action="store_true")
    c.add_argument("--no-images", action="store_true")
    c.add_argument("--grayscale", action="store_true")

    d = sub.add_parser("download-models", help="download models for offline use")
    d.add_argument("--llama", action="store_true", help="GGUF files for the llama.cpp engine (default)")
    d.add_argument("--vlm", action="store_true", help="Granite Docling V2 500M for PyTorch")
    d.add_argument("--fast", action="store_true", help="layout/table/OCR models of the fast engine")
    d.add_argument("--all", action="store_true")

    t = sub.add_parser("selftest", help="check the installation (no models needed)")
    t.add_argument("-o", "--output")

    args = parser.parse_args(argv)
    settings.init_environment(args.threads or None)
    _fix_std_streams()
    _setup_logging(args.verbose)

    cmd = args.cmd or "gui"
    if cmd == "convert":
        return run_convert(args)
    if cmd == "download-models":
        return run_download(args)
    if cmd == "selftest":
        return run_selftest(args)
    return run_gui(args)


if __name__ == "__main__":
    sys.exit(main())
