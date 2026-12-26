"""吉他谱进曲库：上传的拷进来，批量导入的留在原处；读不了的不收。"""

import io
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_pdf_score import draw

from bapu import server


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(server, "JOBS", tmp_path / "jobs")
    return TestClient(server.app)


def gp(gpif: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Content/score.gpif", gpif)
    return buf.getvalue()


def test_upload_pdf(client: TestClient) -> None:
    data = draw([(0, 5, 60), (0, 7, 120), (0, 8, 180), (0, 5, 240)], [60, 120, 180, 240])
    job = client.post("/api/jobs", files={"file": ("solo.pdf", data)}).json()["id"]
    [item] = client.get("/api/jobs").json()
    assert (item["title"], item["kind"], item["state"]) == ("solo", "score", "done")
    score = client.get(f"/api/jobs/{job}/score").json()
    assert "5.1" in score["tex"]
    assert score["audio"] == []


def test_upload_gp(client: TestClient) -> None:
    data = gp(b'<?xml version="1.0"?><GPIF/>')
    job = client.post("/api/jobs", files={"file": ("solo.gp", data)}).json()["id"]
    assert client.get(f"/api/jobs/{job}/score").json()["tex"] is None
    assert client.get(f"/api/jobs/{job}/score/file").content == data


@pytest.mark.parametrize(("name", "data"), [("a.gp", gp(b"\x8f\x01locked")), ("a.gp", b"nope"), ("a.pdf", b"nope")])
def test_unreadable_score_is_refused(client: TestClient, name: str, data: bytes) -> None:
    assert client.post("/api/jobs", files={"file": (name, data)}).status_code == 422
    assert client.get("/api/jobs").json() == []


def test_score_outside_library(client: TestClient, tmp_path: Path) -> None:
    source = tmp_path / "song"
    source.mkdir()
    (source / "a.gp").write_bytes(b"gp")
    (source / "demo.mp3").write_bytes(b"mp3")
    d = server.JOBS / "abc"
    d.mkdir(parents=True)
    audio = [{"id": "demo", "label": "示范", "file": str(source / "demo.mp3"), "offset": 1.5, "scale": 1}]
    server._save_meta(d, {"filename": str(source / "a.gp"), "title": "a", "collection": "套", "audio": audio})
    assert client.get("/api/jobs/abc/score").json()["audio"] == [{"id": "demo", "label": "示范", "offset": 1.5, "scale": 1}]
    assert client.get("/api/jobs/abc/score/audio/demo").content == b"mp3"
    assert client.get("/api/jobs/abc/score/audio/backing").status_code == 404
    assert client.delete("/api/jobs/abc").status_code == 200
    assert (source / "a.gp").exists()
