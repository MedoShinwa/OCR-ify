"""Paths, environment set-up and persisted user preferences.

`init_environment()` must run before docling, torch or huggingface_hub are
imported, because those libraries read their cache locations and thread
counts from environment variables at import time.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent          # .../ocrify
SRC_ROOT = APP_DIR.parent                           # repo root, or <bundle>/app


def _is_writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def bundle_root() -> Path | None:
    """Root of the portable Windows bundle, if we are running from one.

    Bundle layout:  <root>/python/python.exe  and  <root>/app/ocrify/...
    """
    root = SRC_ROOT.parent
    if SRC_ROOT.name == "app" and (root / "python").is_dir():
        return root
    return None


def _default_data_dir() -> Path:
    env = os.environ.get("OCRIFY_HOME")
    if env:
        return Path(env).expanduser().resolve() / "data"
    root = bundle_root()
    if root is not None and _is_writable(root / "data"):
        return root / "data"
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        return base / "OCR-ify"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "ocrify"


DATA_DIR = _default_data_dir()
MODELS_DIR = DATA_DIR / "models"          # pre-downloaded docling model artifacts
HF_CACHE_DIR = DATA_DIR / "hf-cache"      # on-demand downloads (Hugging Face cache)
JOBS_DIR = DATA_DIR / "jobs"              # uploads + intermediate files
LOG_DIR = DATA_DIR / "logs"
SETTINGS_FILE = DATA_DIR / "settings.json"
STATIC_DIR = APP_DIR / "static"


def _windows_documents() -> Path | None:
    """The real Documents folder (it is often redirected, e.g. to OneDrive)."""
    try:
        import ctypes
        import uuid
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                        ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

        folder_id = GUID.from_buffer_copy(uuid.UUID("{FDD39AD0-238F-46AF-ADB4-6C85480369C7}").bytes_le)
        out = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(folder_id), 0, None, ctypes.byref(out)) != 0:
            return None
        try:
            return Path(out.value)
        finally:
            ctypes.windll.ole32.CoTaskMemFree(out)
    except Exception:
        return None


def default_output_dir() -> Path:
    docs = _windows_documents() if sys.platform == "win32" else None
    if docs is None or not docs.is_dir():
        docs = Path.home() / "Documents"
    return (docs if docs.is_dir() else Path.home()) / "OCR-ify"


def cpu_threads() -> int:
    return max(1, os.cpu_count() or 4)


def init_environment(threads: int | None = None) -> None:
    """Point every cache at our data folder and size the CPU thread pools."""
    for d in (DATA_DIR, MODELS_DIR, HF_CACHE_DIR, JOBS_DIR, LOG_DIR):
        d.mkdir(parents=True, exist_ok=True)

    os.environ.setdefault("HF_HOME", str(HF_CACHE_DIR))
    os.environ.setdefault("DOCLING_CACHE_DIR", str(DATA_DIR / "docling-cache"))
    # Quieter, friendlier Hugging Face behaviour for a desktop app.
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    # symlinks need admin/dev-mode on Windows; avoid the warning spam.
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

    n = str(threads or cpu_threads())
    os.environ.setdefault("OMP_NUM_THREADS", n)
    os.environ.setdefault("DOCLING_NUM_THREADS", n)
    os.environ.setdefault("MKL_NUM_THREADS", n)


# --------------------------------------------------------------------------
# User preferences (persisted between runs)
# --------------------------------------------------------------------------

@dataclass
class Preferences:
    output_dir: str = field(default_factory=lambda: str(default_output_dir()))
    # Last used conversion options, so the UI comes back the way it was left.
    last_options: dict = field(default_factory=dict)


_prefs_lock = threading.Lock()


def load_preferences() -> Preferences:
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        prefs = Preferences()
        for key, value in data.items():
            if hasattr(prefs, key):
                setattr(prefs, key, value)
        return prefs
    except (OSError, ValueError):
        return Preferences()


def save_preferences(prefs: Preferences) -> None:
    with _prefs_lock:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(prefs), indent=2), encoding="utf-8")
        tmp.replace(SETTINGS_FILE)
