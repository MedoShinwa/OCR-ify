"""A stand-in for llama-server used by the tests (no model, no GPU needed).

Mimics the parts OCR-ify relies on: the command line, --list-devices, GET /health
(503 while "loading", then 200) and POST /v1/chat/completions. It answers each
page with real DocLang (the built-in sample document) followed by the end-of-text
token, the way llama-server does with --special. Every request and the command
line are appended to $FAKE_LLAMA_LOG as JSON lines, so tests can check them.
"""

import argparse
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def record(entry: dict) -> None:
    path = os.environ.get("FAKE_LLAMA_LOG")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")


def doclang_reply() -> str:
    from docling_core.transforms.serializer.doclang import DocLangDocSerializer

    from ocrify.sample import build_sample_document
    return DocLangDocSerializer(doc=build_sample_document()).serialize().text + "<|end_of_text|>"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list-devices", action="store_true")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--host", default="127.0.0.1")
    args, _unknown = ap.parse_known_args()

    if args.list_devices:
        print("Available devices:")
        if os.environ.get("FAKE_LLAMA_NO_GPU") != "1":
            name = os.environ.get("FAKE_LLAMA_GPU_NAME", "Intel(R) UHD Graphics (Fake)")
            print(f"  Vulkan0: {name} (8072 MiB, 7012 MiB free)")
        return 0
    record({"argv": sys.argv[1:]})
    if os.environ.get("FAKE_LLAMA_FAIL") == "1":
        print("error: failed to load model 'broken.gguf'", flush=True)
        return 1

    started = time.monotonic()
    reply = doclang_reply()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # keep test output quiet
            pass

        def _json(self, code, data):
            body = json.dumps(data).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/health":
                if time.monotonic() - started < 0.6:
                    return self._json(503, {"error": {"code": 503, "message": "Loading model"}})
                return self._json(200, {"status": "ok"})
            self._json(404, {})

        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            req = json.loads(self.rfile.read(n) or b"{}")
            content = req.get("messages", [{}])[0].get("content", [])
            record({"request": {k: v for k, v in req.items() if k != "messages"},
                    "image": any(c.get("type") == "image_url" and
                                 c["image_url"]["url"].startswith("data:image/png;base64,") for c in content),
                    "text": [c.get("text") for c in content if c.get("type") == "text"]})
            self._json(200, {
                "id": "chatcmpl-fake", "object": "chat.completion", "created": int(time.time()),
                "model": "granite-docling-v2-500m",
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": reply}}],
                "usage": {"prompt_tokens": 900, "completion_tokens": 1200, "total_tokens": 2100},
            })

    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
