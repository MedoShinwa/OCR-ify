import io
import time

import pytest

from ocrify.jobs import JobManager
from ocrify.server import _safe_upload_name, create_app


@pytest.fixture
def client(native_engine):
    app = create_app(JobManager(native_engine), port=7865)
    app.config["TESTING"] = True
    c = app.test_client()
    c.token = app.config["OCRIFY_TOKEN"]
    return c


def _h(c):
    return {"X-OCRify-Token": c.token, "Host": "127.0.0.1:7865"}


def test_security(client):
    assert client.get("/api/ping", headers={"Host": "127.0.0.1:7865"}).status_code == 200
    assert client.get("/api/info", headers={"Host": "127.0.0.1:7865"}).status_code == 403
    assert client.get("/api/info", headers={**_h(client), "Host": "evil.com"}).status_code == 403
    assert client.get("/static/../server.py", headers=_h(client)).status_code == 404
    page = client.get("/", headers={"Host": "localhost:7865"}).get_data(as_text=True)
    assert client.token in page


def test_upload_convert_download(client, sample_pdf):
    r = client.post("/api/upload", headers=_h(client),
                    data={"file": (io.BytesIO(sample_pdf.read_bytes()), "تقرير report.pdf")})
    assert r.status_code == 200, r.json
    up = r.json
    assert up["pages"] == 5 and up["filename"] == "تقرير report.pdf"
    r = client.post("/api/jobs", headers=_h(client),
                    json={"upload_id": up["upload_id"], "options": {"engine": "fast", "make_summary": True}})
    job_id = r.json["job"]["id"]
    for _ in range(120):
        job = client.get(f"/api/jobs/{job_id}", headers=_h(client)).json["job"]
        if job["state"] not in ("queued", "running"):
            break
        time.sleep(0.25)
    assert job["state"] == "done", job
    assert set(job["outputs"]) >= {"full", "summary", "md"}
    pdf = client.get(f"/api/jobs/{job_id}/file/full?t={client.token}", headers={"Host": "127.0.0.1:7865"})
    assert pdf.status_code == 200 and pdf.data[:5] == b"%PDF-"
    # re-layout without converting again
    r = client.post(f"/api/jobs/{job_id}/rerender", headers=_h(client), json={"options": {"columns": 2}})
    assert r.status_code == 200 and r.json["job"]["kind"] == "render"


def test_rejects_unsupported(client):
    r = client.post("/api/upload", headers=_h(client), data={"file": (io.BytesIO(b"hi"), "notes.txt")})
    assert r.status_code == 400 and "Unsupported" in r.json["error"]
    r = client.post("/api/upload", headers=_h(client), data={"file": (io.BytesIO(b"not a pdf"), "x.pdf")})
    assert r.status_code == 400


def test_safe_upload_name():
    assert _safe_upload_name("../../etc/pass wd.PDF") == "pass wd.pdf"
    assert _safe_upload_name("تقرير.pdf") == "تقرير.pdf"
    assert _safe_upload_name("<>|.png") == "document.png"
