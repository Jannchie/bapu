"""Cover common M4A codecs and failure paths."""

import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from bapu import audio


@pytest.mark.parametrize("codec", ["flac", "aac"])
def test_m4a(tmp_path: Path, codec: str) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg unavailable")
    source = tmp_path / "音 楽.M4A"
    subprocess.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.5",
            "-c:a",
            codec,
            "-strict",
            "-2",
            "-f",
            "mp4",
            str(source),
        ],
        check=True,
    )
    original = source.read_bytes()
    wav = audio.decode_m4a(source, tmp_path / "stems")
    assert sf.info(wav).channels == 2
    assert sf.info(wav).samplerate == 44100
    signal, rate = audio.load(source, sr=22050, mono=True)
    assert rate == 22050
    assert signal.shape[0] == 1
    assert signal.shape[1] / rate == pytest.approx(0.5, abs=0.05)
    assert np.max(np.abs(signal)) > 0.05
    assert source.read_bytes() == original


def test_bad_input(tmp_path: Path) -> None:
    if not shutil.which("ffmpeg"):
        pytest.skip("FFmpeg unavailable")
    source = tmp_path / "bad.m4a"
    source.write_bytes(b"bad file")
    with pytest.raises(ValueError, match="M4A"):
        audio.decode_m4a(source, tmp_path)
    assert not (tmp_path / "source.wav").exists()


def test_missing_ffmpeg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")
    with pytest.raises(RuntimeError, match="FFmpeg"):
        audio.decode_m4a(tmp_path / "track.m4a", tmp_path)
