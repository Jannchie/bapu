import json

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


def test_apply_leaves_hand_edits_alone(job):
    redo._save(job, "guitar", "muscriptor", redo.Candidate("muscriptor", []))
    (job / pipeline.EDITS).write_text(json.dumps({"guitar": []}))
    before = (job / "raw.json").read_text()
    with pytest.raises(ValueError, match="手改过"):
        redo.apply(job, "guitar", "muscriptor")
    assert (job / "raw.json").read_text() == before
