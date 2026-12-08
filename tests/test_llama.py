"""The llama.cpp engine, end to end through Docling's API engine, with a fake llama-server."""

import json
import os
import stat
import sys
import threading
from pathlib import Path

import pytest

from ocrify import llama
from ocrify.engine import ConversionError, Engine
from ocrify.options import JobOptions
from ocrify.render import DocMeta, render_outputs

FAKE = Path(__file__).with_name("fake_llama_server.py")


@pytest.fixture
def fake_llama(tmp_path, monkeypatch):
    """Point OCR-ify at the fake server and at dummy GGUF files."""
    if sys.platform == "win32":
        launcher = tmp_path / "llama-server.bat"
        launcher.write_text(f'@"{sys.executable}" "{FAKE}" %*\n')
    else:
        launcher = tmp_path / "llama-server"
        launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n')
        launcher.chmod(launcher.stat().st_mode | stat.S_IEXEC)
    gguf = tmp_path / "gguf"
    gguf.mkdir()
    for name in (llama.GGUF_TEXT["q8"][0], llama.GGUF_TEXT["q4"][0], llama.GGUF_MMPROJ):
        (gguf / name).write_bytes(b"GGUF" + b"\0" * 2_000_000)
    log = tmp_path / "fake.jsonl"
    monkeypatch.setenv("OCRIFY_LLAMA_SERVER", str(launcher))
    monkeypatch.setenv("OCRIFY_GGUF_DIR", str(gguf))
    monkeypatch.setenv("FAKE_LLAMA_LOG", str(log))
    llama._devices_cache.clear()
    yield log
    llama._devices_cache.clear()


def _entries(log: Path):
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def test_parse_devices():
    out = ("ggml_vulkan: Found 1 Vulkan devices:\nAvailable devices:\n"
           "  Vulkan0: Intel(R) UHD Graphics (8072 MiB, 7012 MiB free)\n")
    (d,) = llama.parse_devices(out)
    assert (d.name, d.description, d.total_mb, d.free_mb, d.is_gpu) == (
        "Vulkan0", "Intel(R) UHD Graphics", 8072, 7012, True)


def test_status_and_devices(fake_llama):
    st = llama.status()
    assert st["ready"] and set(st["quants"]) == {"q8", "q4"}
    assert [d.name for d in llama.gpu_devices()] == ["Vulkan0"]


def test_gpu_conversion_end_to_end(fake_llama, sample_pdf, tmp_path):
    engine = Engine()
    events = []
    opts = JobOptions(engine="llama", llama_device="gpu", llama_quant="q4", page_to=2)
    try:
        res = engine.convert(sample_pdf, opts, lambda m, d, t: events.append(m), threading.Event())
        assert engine.llama is not None and engine.llama.running()
        assert "UHD Graphics" in engine.llama.device_label
    finally:
        engine.release()
    assert engine.llama is None  # "free memory" stops the server

    entries = _entries(fake_llama)
    argv = next(e["argv"] for e in entries if "argv" in e)
    joined = " ".join(argv)
    for flag in ("--special", "--jinja", "--mmproj", "--parallel 1", "--device Vulkan0", "--n-gpu-layers 999",
                 "--host 127.0.0.1", "--cache-ram 0"):
        assert flag in joined, flag
    assert llama.GGUF_TEXT["q4"][0] in joined
    requests = [e for e in entries if "request" in e]
    assert len(requests) == 2  # one request per page
    for r in requests:
        assert r["image"] and r["text"] == ["<doclang>"]
        assert r["request"]["stop"] == []          # keep the closing </doclang>
        assert r["request"]["temperature"] == 0.0
        assert r["request"]["max_tokens"] >= 4096
    assert any("Starting llama.cpp" in m for m in events)

    doc = res.document
    assert sorted(doc.pages) == [1, 2]
    assert len(doc.tables) == 2  # the DocLang reply has one table per page
    md = doc.export_to_markdown()
    assert "Home Solar Energy" in md and "Monthly results" in md

    out = render_outputs(doc, source_path=sample_pdf,
                         meta=DocMeta(title="", source_name=sample_pdf.name, total_pages=5,
                                      pages_converted=res.pages, engine_label="llama.cpp"),
                         opts=opts, out_dir=tmp_path / "out", base_name=sample_pdf.name)
    assert out.pages["full"] >= 2


def test_cpu_mode_and_server_reuse(fake_llama, sample_pdf):
    engine = Engine()
    opts = JobOptions(engine="llama", llama_device="cpu", page_to=1)
    try:
        engine.convert(sample_pdf, opts, lambda *a: None, threading.Event())
        first = engine.llama
        engine.convert(sample_pdf, opts, lambda *a: None, threading.Event())
        assert engine.llama is first  # kept running between jobs when not freed
        assert engine.llama.device_label == "CPU"
    finally:
        engine.release()
    argvs = [e["argv"] for e in _entries(fake_llama) if "argv" in e]
    assert len(argvs) == 1
    joined = " ".join(argvs[0])
    assert "--device none" in joined and "--no-mmproj-offload" in joined


def test_gpu_requested_but_missing_falls_back_to_cpu(fake_llama, sample_pdf, monkeypatch):
    monkeypatch.setenv("FAKE_LLAMA_NO_GPU", "1")
    engine = Engine()
    try:
        engine.convert(sample_pdf, JobOptions(engine="llama", llama_device="gpu", page_to=1),
                       lambda *a: None, threading.Event())
        assert engine.llama.device_label.startswith("CPU")
    finally:
        engine.release()


def test_server_start_failure_is_reported(fake_llama, sample_pdf, monkeypatch):
    monkeypatch.setenv("FAKE_LLAMA_FAIL", "1")
    engine = Engine()
    with pytest.raises(ConversionError) as err:
        engine.convert(sample_pdf, JobOptions(engine="llama", page_to=1), lambda *a: None, threading.Event())
    assert "failed to load model" in str(err.value)
    assert engine.llama is None


def test_missing_files_give_clear_errors(sample_pdf, monkeypatch, tmp_path):
    monkeypatch.setenv("OCRIFY_LLAMA_SERVER", str(tmp_path / "nope"))
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(llama, "_search_dirs_exe", lambda: [])
    with pytest.raises(ConversionError, match="llama-server was not found"):
        Engine().convert(sample_pdf, JobOptions(engine="llama"), lambda *a: None, threading.Event())


def test_job_manager_frees_memory_after_conversion(fake_llama, sample_pdf):
    import time

    from ocrify.jobs import JobManager
    mgr = JobManager(Engine())
    job = mgr.submit_convert(sample_pdf, sample_pdf.name,
                             JobOptions(engine="llama", page_to=1, export_md=False, free_memory=True))
    for _ in range(200):
        if job.state not in ("queued", "running"):
            break
        time.sleep(0.1)
    assert job.state == "done", job.error
    assert "s/page on Intel(R) UHD Graphics (Fake)" in job.speed
    assert not mgr.engine.loaded()
    assert any("Freed the model memory" in line for line in job.log)
    os.environ.pop("FAKE_LLAMA_NO_GPU", None)
