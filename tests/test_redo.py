import json
from types import SimpleNamespace

import numpy as np
import pytest

from bapu import pipeline, redo
from bapu.notes import Note


def test_splice_replaces_only_the_bars_asked_for():
    old = [Note(0, 3, 60), Note(2.5, 3, 62), Note(4, 5, 64)]
    new = [Note(1, 2, 70), Note(2, 4.5, 71), Note(4.2, 5, 72)]
    assert redo.splice(old, new, 2, 4) == [Note(0, 2, 60), Note(2, 4, 71), Note(4, 5, 64)]


@pytest.fixture
def job(tmp_path, monkeypatch):
    note = Note(0, 1, 60).to_dict()
    raw = {"parts": {"guitar": [note], "vocals": [note]}, "detail": {"vocals": [note]}, "tuning": 0.1}
    (tmp_path / "raw.json").write_text(json.dumps(raw))
    monkeypatch.setattr(pipeline, "arrange", lambda *a, **k: {})
    return tmp_path


def test_apply_and_go_back(job):
    before = json.loads((job / "raw.json").read_text())
    redo._save(job, "vocals", "some", redo.Candidate("some", [Note(0, 1, 65).to_dict()], 0.3))
    redo.apply(job, "vocals", "some")
    after = json.loads((job / "raw.json").read_text())
    assert after["parts"]["vocals"][0]["pitch"] == 65 and after["tuning"] == 0.3
    assert after["detail"] == {} and after["parts"]["guitar"] == before["parts"]["guitar"]
    redo.apply(job, "vocals", redo.PREVIOUS)
    assert json.loads((job / "raw.json").read_text()) == before


def _sing(*pitches: int):
    """假的转写方法：每个音高从 0 秒起唱一秒，保留经过音的版本多一个 0.5 秒处的音"""
    notes = [Note(i, i + 1, p) for i, p in enumerate(pitches)]
    return lambda y, sr: pipeline.Transcribed(notes, 0.2, [*notes, Note(0.5, 1, 70)])


def test_vocals_keep_the_version_with_passing_notes(job, monkeypatch):
    (job / "meta.json").write_text(json.dumps({"filename": "a.wav"}))
    monkeypatch.setattr(redo, "_sound", lambda *a: (np.zeros(10 * 100), 100))
    monkeypatch.setattr(redo, "methods", lambda part: ("m", {"m": _sing(65)}))
    redo.redo(job, "vocals")
    redo.apply(job, "vocals", "m")
    raw = json.loads((job / "raw.json").read_text())
    assert [n["pitch"] for n in raw["parts"]["vocals"]] == [65]
    assert [n["pitch"] for n in raw["detail"]["vocals"]] == [65, 70]


def test_a_few_bars_are_replaced_in_both_versions(job, monkeypatch):
    raw = json.loads((job / "raw.json").read_text())
    raw["parts"]["vocals"] = [Note(t, t + 1, 60).to_dict() for t in range(6)]
    raw["detail"]["vocals"] = [Note(t, t + 1, 62).to_dict() for t in range(6)]
    (job / "raw.json").write_text(json.dumps(raw))
    (job / "meta.json").write_text(json.dumps({"filename": "a.wav"}))
    monkeypatch.setattr(pipeline, "load_raw", pipeline.stored_raw)
    monkeypatch.setattr(pipeline, "compute", lambda *a: SimpleNamespace(bars=[0, 1, 2], bar_times=[0, 2, 4, 6]))
    monkeypatch.setattr(redo, "_sound", lambda *a: (np.zeros(10 * 100), 100))
    monkeypatch.setattr(redo, "methods", lambda part: ("m", {"m": _sing(64, 65, 66, 67, 68, 69)}))
    redo.redo(job, "vocals", bars=(2, 2))
    c = redo._read(job / "candidates/vocals/m@2-2.json")
    assert [n["pitch"] for n in c.notes] == [60, 60, 66, 67, 60, 60]
    assert [n["pitch"] for n in c.detail] == [62, 62, 66, 67, 62, 62]
    assert c.tuning is None


def test_apply_leaves_hand_edits_alone(job):
    redo._save(job, "guitar", "muscriptor", redo.Candidate("muscriptor", []))
    (job / pipeline.EDITS).write_text(json.dumps({"guitar": []}))
    before = (job / "raw.json").read_text()
    with pytest.raises(ValueError, match="手改过"):
        redo.apply(job, "guitar", "muscriptor")
    assert (job / "raw.json").read_text() == before
