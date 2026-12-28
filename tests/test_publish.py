"""放进播放器曲库的格式。"""

import json
from pathlib import Path

import pytest
from test_pdf_score import draw

from bapu.publish import beat_times, publish


def job(root: Path, name: str, meta: dict, **files: bytes) -> Path:
    d = root / "jobs" / name
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    for file, data in files.items():
        (d / file.replace("__", ".")).write_bytes(data)
    return d


def song(root: Path, name: str) -> dict:
    return json.loads((root / "lib" / name / "song.json").read_text(encoding="utf-8"))


def test_pdf_becomes_alphatex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = draw([(0, 5, 60), (0, 7, 120), (0, 8, 180), (0, 5, 240)], [60, 120, 180, 240])
    d = job(tmp_path, "a", {"filename": "solo.pdf", "title": "solo", "collection": "套"}, solo__pdf=data)
    assert publish(d, tmp_path / "lib") == "added"
    s = song(tmp_path, "a")
    assert (s["title"], s["collection"], s["score"]) == ("solo", "套", "score.alphatex")
    assert "5.1" in (tmp_path / "lib" / "a" / "score.alphatex").read_text(encoding="utf-8")
    # PDF 没变就不重读
    monkeypatch.setattr("bapu.publish.read_pdf", lambda _: pytest.fail("又读了一遍 PDF"))
    assert publish(d, tmp_path / "lib") == "same"


def test_guitar_pro_stays_where_it_is(tmp_path: Path) -> None:
    audio = [{"id": "demo", "label": "示范", "file": "x.mp3", "offset": 1.5, "scale": 1}]
    d = job(tmp_path, "a", {"filename": "solo.gp", "audio": audio}, solo__gp=b"gp")
    publish(d, tmp_path / "lib")
    assert Path(song(tmp_path, "a")["score"]).read_bytes() == b"gp"
    assert song(tmp_path, "a")["audio"] == audio


def test_transcription_follows_the_recording(tmp_path: Path) -> None:
    analysis = {"duration": 5, "alphatex": "1.1", "grid": {"beats": [0, 1, 2.5, 4]},
                "bars": [{"time": 0, "start_beat": 0, "beats": 2}, {"time": 2.5, "start_beat": 2, "beats": 2}]}
    assert beat_times(analysis) == [[0, 1, 2.5], [2.5, 4, 5]]
    d = job(tmp_path, "a", {"filename": "s.mp3"}, s__mp3=b"mp3", analysis__json=json.dumps(analysis).encode())
    publish(d, tmp_path / "lib")
    [recording] = song(tmp_path, "a")["audio"]
    assert Path(recording["file"]).read_bytes() == b"mp3"
    assert recording["beats"] == [[0, 1, 2.5], [2.5, 4, 5]]
    # MIDI 用关联的录音
    m = job(tmp_path, "b", {"filename": "input.mid", "audio_job": "a"}, analysis__json=json.dumps(analysis).encode())
    publish(m, tmp_path / "lib")
    assert song(tmp_path, "b")["audio"][0]["file"] == recording["file"]


def test_unfinished_and_removed_are_left_out(tmp_path: Path) -> None:
    d = job(tmp_path, "a", {"filename": "s.mp3"}, s__mp3=b"")
    assert publish(d, tmp_path / "lib") == "skipped"
    g = job(tmp_path, "b", {"filename": "s.gp"}, s__gp=b"")
    publish(g, tmp_path / "lib")
    (tmp_path / "lib" / "b" / "song.json").write_text('{"removed": true}', encoding="utf-8")
    assert publish(g, tmp_path / "lib") == "removed"
    assert publish(g, tmp_path / "lib", restore=True) == "updated"
