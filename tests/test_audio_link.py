"""Check that source audio is linked without redirecting score downloads."""

from pathlib import Path

import pytest
from fastapi import HTTPException

from bapu import server


def test_link_recording(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "JOBS", tmp_path)
    midi = tmp_path / "score"
    audio = tmp_path / "song"
    for job, name in [(midi, "input.mid"), (audio, "song.mp3")]:
        job.mkdir()
        (job / name).touch()
        (job / "analysis.json").touch()
        server._save_meta(job, {"filename": name})
    (audio / "stems").mkdir()
    (audio / "stems" / "bass.wav").touch()
    (midi / "transcription.mid").touch()
    assert server.job_files("score")["audio"] == []
    files = server.link_audio("score", server.AudioLink(audio_job="song"))
    assert [item["id"] for item in files["audio"]] == ["source", "bass"]
    assert server.job_file("score", "source").path == audio / "song.mp3"
    assert server.job_file("score", "bass.wav").path == audio / "stems/bass.wav"
    assert (
        server.job_file("score", "transcription.mid").path == midi / "transcription.mid"
    )
    with pytest.raises(HTTPException):
        server.link_audio("score", server.AudioLink(audio_job="score"))
    assert server.link_audio("score", server.AudioLink())["audio"] == []
    assert (audio / "song.mp3").is_file()
