import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import librosa
import numpy as np
import soundfile as sf


def decode_m4a(src: Path, directory: Path) -> Path:
    """Normalize the first audio stream for analysis and browser playback."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("读取 M4A 需要 FFmpeg，请安装并将 ffmpeg 加入 PATH")
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "source.wav"
    with TemporaryDirectory(dir=directory) as tmp:
        output = Path(tmp) / "decoded.wav"
        result = subprocess.run(
            [
                ffmpeg,
                "-nostdin",
                "-v",
                "error",
                "-f",
                "mov",
                "-i",
                str(src.resolve()),
                "-map",
                "0:a:0",
                "-ar",
                "44100",
                "-ac",
                "2",
                "-c:a",
                "pcm_s16le",
                str(output),
            ],
            capture_output=True,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode or not output.exists() or sf.info(output).frames == 0:
            detail = result.stderr.decode("utf-8", errors="replace").strip()[-350:]
            raise ValueError(f"M4A 解码失败，请检查音频文件。{detail}")
        output.replace(target)
    return target


def load(
    path: str | Path, sr: int | None = 44100, mono: bool = False
) -> tuple[np.ndarray, int]:
    """读音频，返回 (channels, samples) 的 float32 数组。"""
    if Path(path).suffix.lower() == ".m4a":
        with TemporaryDirectory() as tmp:
            return load(decode_m4a(Path(path), Path(tmp)), sr=sr, mono=mono)
    y, sr_out = librosa.load(str(path), sr=sr, mono=mono)
    if y.ndim == 1:
        y = y[None, :]
    return y.astype(np.float32), int(sr_out)


def to_mono(y: np.ndarray) -> np.ndarray:
    return y.mean(axis=0) if y.ndim == 2 else y


def save(path: str | Path, y: np.ndarray, sr: int) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), y.T if y.ndim == 2 else y, sr)
