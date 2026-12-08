"""llama.cpp backend: run Granite Docling V2 500M in llama-server (Vulkan GPU or CPU).

OCR-ify starts a private llama-server on 127.0.0.1, sends it one page image at a
time through Docling's OpenAI-compatible VLM engine, and stops it again when the
conversion ends (unless "free memory after each conversion" is switched off).

Files it needs:
* llama-server(.exe) built with Vulkan, from a llama.cpp that supports the
  `granite_docling` architecture (shipped in the Windows bundle under llama/).
* GGUF files: the text model (Q8_0 or Q4_K_M) and the vision part (mmproj),
  shipped under models/gguf/ or downloaded into DATA_DIR/models/gguf/.
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from . import settings

log = logging.getLogger("ocrify.llama")

EXE_NAME = "llama-server.exe" if sys.platform == "win32" else "llama-server"

# Canonical file names (what the GitHub build produces from IBM's official weights).
# For each quality level the first file found is used.
GGUF_TEXT = {
    "q8": ["granite-docling-v2-500m-Q8_0.gguf", "granite-docling-v2-500m-f16.gguf"],
    "q4": ["granite-docling-v2-500m-Q4_K_M.gguf"],
}
GGUF_MMPROJ = "granite-docling-v2-500m-mmproj-f16.gguf"
QUANT_LABELS = {"q8": "8-bit (Q8_0, most accurate)", "q4": "4-bit (Q4_K_M, smallest and fastest)"}

# Fallback when nothing is bundled: community conversions on Hugging Face.
# (Made with an earlier commit of the same llama.cpp port; the bundled files are preferred.)
COMMUNITY_REPO = "MohammadAminDHM/granite-docling-v2-500m-llama.cpp"
COMMUNITY_FILES = {  # key -> (remote name, local canonical name)
    "q4": ("granite-docling-v2-500m-text-Q4_K_M.gguf", "granite-docling-v2-500m-Q4_K_M.gguf"),
    "q8": ("granite-docling-v2-500m-text-f16.gguf", "granite-docling-v2-500m-f16.gguf"),  # no Q8_0 upload
    "mmproj": ("granite-docling-v2-500m-mmproj-f16.gguf", "granite-docling-v2-500m-mmproj-f16.gguf"),
}

CTX_SIZE = 10240          # page prompt (~1k tokens on the coarse route) + up to 8192 output tokens
REQUEST_TIMEOUT = 3600.0  # seconds per page; a slow CPU can need minutes for a dense page
START_TIMEOUT = 300.0     # model load + GPU warm-up


class LlamaError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Locating files
# ---------------------------------------------------------------------------

def _search_dirs_exe() -> list[Path]:
    dirs = []
    env = os.environ.get("OCRIFY_LLAMA_DIR")
    if env:
        dirs.append(Path(env))
    root = settings.bundle_root()
    if root is not None:
        dirs.append(root / "llama")
    dirs += [settings.SRC_ROOT / "llama", settings.DATA_DIR / "llama"]
    return dirs


def find_server() -> Path | None:
    env = os.environ.get("OCRIFY_LLAMA_SERVER")
    if env and Path(env).is_file():
        return Path(env)
    for d in _search_dirs_exe():
        p = d / EXE_NAME
        if p.is_file():
            return p
    found = shutil.which("llama-server")
    return Path(found) if found else None


def gguf_dirs() -> list[Path]:
    dirs = []
    env = os.environ.get("OCRIFY_GGUF_DIR")
    if env:
        dirs.append(Path(env))
    root = settings.bundle_root()
    if root is not None:
        dirs.append(root / "models" / "gguf")
    dirs += [settings.SRC_ROOT / "models" / "gguf", settings.MODELS_DIR / "gguf"]
    return dirs


def find_gguf(name: str) -> Path | None:
    for d in gguf_dirs():
        p = d / name
        if p.is_file() and p.stat().st_size > 1_000_000:
            return p
    return None


def text_model(quant: str) -> Path | None:
    for name in GGUF_TEXT.get(quant, GGUF_TEXT["q8"]):
        path = find_gguf(name)
        if path is not None:
            return path
    return None


def model_files(quant: str) -> tuple[Path | None, Path | None]:
    """(text model, mmproj) for a quality level, falling back to the other level."""
    text = text_model(quant) or text_model("q4" if quant == "q8" else "q8")
    return text, find_gguf(GGUF_MMPROJ)


def available_quants() -> list[str]:
    return [q for q in GGUF_TEXT if text_model(q)]


def download_models(quants: set[str], report=print) -> None:
    """Fetch GGUF files from the community repository into DATA_DIR/models/gguf."""
    from huggingface_hub import hf_hub_download

    target = settings.MODELS_DIR / "gguf"
    target.mkdir(parents=True, exist_ok=True)
    keys = ["mmproj"] + [q for q in ("q8", "q4") if q in quants]
    for key in keys:
        present = find_gguf(GGUF_MMPROJ) if key == "mmproj" else text_model(key)
        if present is not None:
            report(f"{present.name}: already present")
            continue
        remote, canonical = COMMUNITY_FILES[key]
        report(f"Downloading {remote} from {COMMUNITY_REPO}…")
        path = hf_hub_download(COMMUNITY_REPO, remote, local_dir=str(target / ".download"))
        shutil.move(path, target / canonical)
    shutil.rmtree(target / ".download", ignore_errors=True)


# ---------------------------------------------------------------------------
# Devices
# ---------------------------------------------------------------------------

@dataclass
class Device:
    name: str          # e.g. "Vulkan0"
    description: str   # e.g. "Intel(R) UHD Graphics"
    total_mb: int = 0
    free_mb: int = 0

    @property
    def is_gpu(self) -> bool:
        return not self.name.upper().startswith("CPU")


_DEVICE_RE = re.compile(r"^\s*([\w.\-]+):\s*(.+?)\s*\((\d+)\s*MiB,\s*(\d+)\s*MiB free\)\s*$")
_devices_cache: dict[str, list[Device]] = {}
_devices_lock = threading.Lock()


def parse_devices(output: str) -> list[Device]:
    devices = []
    for line in output.splitlines():
        m = _DEVICE_RE.match(line)
        if m:
            devices.append(Device(m.group(1), m.group(2), int(m.group(3)), int(m.group(4))))
    return devices


def _popen_flags() -> dict:
    if sys.platform == "win32":
        return {"creationflags": 0x08000000}  # CREATE_NO_WINDOW: no console pops up
    return {}


def list_devices(exe: Path | None = None, refresh: bool = False) -> list[Device]:
    """GPUs llama.cpp can use (via `llama-server --list-devices`)."""
    exe = exe or find_server()
    if exe is None:
        return []
    key = str(exe)
    with _devices_lock:
        if not refresh and key in _devices_cache:
            return _devices_cache[key]
        try:
            out = subprocess.run([str(exe), "--list-devices"], capture_output=True, text=True,
                                 timeout=60, cwd=str(exe.parent), **_popen_flags())
            devices = parse_devices((out.stdout or "") + "\n" + (out.stderr or ""))
        except Exception as exc:
            log.warning("Could not list llama.cpp devices: %s", exc)
            devices = []
        _devices_cache[key] = devices
        return devices


def gpu_devices(exe: Path | None = None) -> list[Device]:
    return [d for d in list_devices(exe) if d.is_gpu]


# ---------------------------------------------------------------------------
# Windows: kill llama-server if OCR-ify dies (job object)
# ---------------------------------------------------------------------------

_job_handle = None


def _attach_to_kill_on_close_job(pid: int) -> None:
    """Put the child in a job object that Windows closes (and kills) with our process."""
    global _job_handle
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.OpenProcess.restype = wintypes.HANDLE
        if _job_handle is None:
            job = kernel32.CreateJobObjectW(None, None)
            if not job:
                return

            class IO_COUNTERS(ctypes.Structure):
                _fields_ = [(n, ctypes.c_ulonglong) for n in (
                    "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                    "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

            class BASIC(ctypes.Structure):
                _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                            ("PerJobUserTimeLimit", ctypes.c_longlong),
                            ("LimitFlags", wintypes.DWORD),
                            ("MinimumWorkingSetSize", ctypes.c_size_t),
                            ("MaximumWorkingSetSize", ctypes.c_size_t),
                            ("ActiveProcessLimit", wintypes.DWORD),
                            ("Affinity", ctypes.c_size_t),
                            ("PriorityClass", wintypes.DWORD),
                            ("SchedulingClass", wintypes.DWORD)]

            class EXTENDED(ctypes.Structure):
                _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO_COUNTERS),
                            ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                            ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

            info = EXTENDED()
            info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            ok = kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
            if not ok:
                kernel32.CloseHandle(job)
                return
            _job_handle = job
        proc = kernel32.OpenProcess(0x0101, False, pid)  # PROCESS_TERMINATE | PROCESS_SET_QUOTA
        if proc:
            kernel32.AssignProcessToJobObject(_job_handle, proc)
            kernel32.CloseHandle(proc)
    except Exception as exc:  # never fatal: atexit still stops the server normally
        log.debug("Job object setup failed: %s", exc)


# ---------------------------------------------------------------------------
# The server process
# ---------------------------------------------------------------------------

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@dataclass
class ServerConfig:
    exe: Path
    text_model: Path
    mmproj: Path
    device: str = "gpu"            # "gpu" | "cpu"
    threads: int = 0
    gpu_name: str = ""             # e.g. "Vulkan0" (empty: first GPU)
    extra_args: list[str] = field(default_factory=list)

    def key(self) -> tuple:
        return (str(self.exe), str(self.text_model), str(self.mmproj), self.device,
                self.threads, self.gpu_name, tuple(self.extra_args))


class LlamaServer:
    def __init__(self, cfg: ServerConfig) -> None:
        self.cfg = cfg
        self.port = 0
        self.proc: subprocess.Popen | None = None
        self.log_path = settings.LOG_DIR / "llama-server.log"
        self.device_label = "CPU"
        self._log_file = None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def chat_url(self) -> str:
        return f"{self.base_url}/v1/chat/completions"

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def build_args(self) -> list[str]:
        c = self.cfg
        threads = c.threads or settings.cpu_threads()
        args = [
            str(c.exe),
            "--model", str(c.text_model),
            "--mmproj", str(c.mmproj),
            "--host", "127.0.0.1", "--port", str(self.port),
            "--ctx-size", str(CTX_SIZE),
            "--parallel", "1",            # one page at a time; the whole context for it
            "--threads", str(threads),
            "--special",                  # keep DocLang tags and location tokens in replies
            "--jinja",                    # use the model's own chat template
            "--reasoning-format", "none",
            "--cache-ram", "0",           # no prompt cache: pages never repeat
            "--no-webui",
        ]
        if c.device == "gpu":
            gpus = gpu_devices(c.exe)
            chosen = next((d for d in gpus if d.name == c.gpu_name), gpus[0] if gpus else None)
            if chosen is not None:
                args += ["--device", chosen.name, "--n-gpu-layers", "999"]
                self.device_label = f"{chosen.description} ({chosen.name})"
            else:
                args += ["--device", "none", "--n-gpu-layers", "0", "--no-mmproj-offload"]
                self.device_label = "CPU (no Vulkan GPU found)"
        else:
            args += ["--device", "none", "--n-gpu-layers", "0", "--no-mmproj-offload"]
            self.device_label = "CPU"
        return args + list(c.extra_args)

    def start(self, progress=lambda msg: None, cancel: threading.Event | None = None) -> None:
        if self.running():
            return
        self.port = _free_port()
        args = self.build_args()
        settings.LOG_DIR.mkdir(parents=True, exist_ok=True)
        self._log_file = open(self.log_path, "w", encoding="utf-8", errors="replace")
        self._log_file.write(" ".join(f'"{a}"' if " " in a else a for a in args) + "\n\n")
        self._log_file.flush()
        log.info("Starting llama-server on %s: %s", self.device_label, " ".join(args[1:]))
        progress(f"Starting llama.cpp on {self.device_label}…")
        try:
            self.proc = subprocess.Popen(args, stdout=self._log_file, stderr=subprocess.STDOUT,
                                         stdin=subprocess.DEVNULL, cwd=str(self.cfg.exe.parent),
                                         **_popen_flags())
        except OSError as exc:
            raise LlamaError(f"Could not start llama-server: {exc}") from exc
        _attach_to_kill_on_close_job(self.proc.pid)
        _running.add(self)

        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline:
            if cancel is not None and cancel.is_set():
                self.stop()
                return
            if self.proc.poll() is not None:
                tail = self.log_tail()
                self.stop()
                raise LlamaError("llama-server stopped while loading the model.\n" + tail)
            try:
                with urllib.request.urlopen(self.base_url + "/health", timeout=2) as r:
                    if r.status == 200 and json.loads(r.read() or b"{}").get("status", "ok") == "ok":
                        log.info("llama-server ready on port %s", self.port)
                        return
            except urllib.error.HTTPError as e:  # 503 while the model loads
                if e.code != 503:
                    log.debug("health: HTTP %s", e.code)
            except (urllib.error.URLError, OSError, ValueError):
                pass
            time.sleep(0.5)
        tail = self.log_tail()
        self.stop()
        raise LlamaError("llama-server did not become ready in time.\n" + tail)

    def log_tail(self, lines: int = 15) -> str:
        try:
            if self._log_file:
                self._log_file.flush()
            text = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            return "\n".join(text[-lines:])
        except OSError:
            return ""

    def memory_mb(self) -> float:
        if not self.running():
            return 0.0
        try:
            import psutil
            return psutil.Process(self.proc.pid).memory_info().rss / 1e6
        except Exception:
            return 0.0

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is not None and proc.poll() is None:
            log.info("Stopping llama-server (pid %s)", proc.pid)
            try:
                proc.terminate()
                proc.wait(timeout=10)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=5)
                except Exception:
                    pass
        if self._log_file is not None:
            try:
                self._log_file.close()
            except Exception:
                pass
            self._log_file = None
        _running.discard(self)


_running: set[LlamaServer] = set()


@atexit.register
def _stop_all() -> None:
    for server in list(_running):
        server.stop()


def status() -> dict:
    exe = find_server()
    quants = available_quants()
    mmproj = find_gguf(GGUF_MMPROJ)
    return {
        "server": str(exe) if exe else "",
        "quants": quants,
        "mmproj": bool(mmproj),
        "ready": bool(exe and quants and mmproj),
        "gguf_dirs": [str(d) for d in gguf_dirs()],
    }
