from pathlib import Path

import librosa
import numpy as np
import soundfile as sf


def load(path: str | Path, sr: int | None = 44100, mono: bool = False) -> tuple[np.ndarray, int]:
    """读音频，返回 (channels, samples) 的 float32 数组。"""
    y, sr_out = librosa.load(str(path), sr=sr, mono=mono)
    if y.ndim == 1:
        y = y[None, :]
    return y.astype(np.float32), int(sr_out)


def to_mono(y: np.ndarray) -> np.ndarray:
    return y.mean(axis=0) if y.ndim == 2 else y


def save(path: str | Path, y: np.ndarray, sr: int) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), y.T if y.ndim == 2 else y, sr)
