#!/usr/bin/env sh
# Run OCR-ify from source on Linux/macOS (creates .venv on first run).
set -e
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
    python3 -m venv .venv
    .venv/bin/pip install --upgrade pip
    if [ "$(uname)" = "Linux" ]; then
        .venv/bin/pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
    fi
    .venv/bin/pip install -r requirements.txt
fi
exec .venv/bin/python -m ocrify "$@"
