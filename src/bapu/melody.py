"""CREPE 音高跟踪和整体音准估计（人声转写的后处理用）。"""

import librosa
import numpy as np
import scipy.ndimage
import torch
import torchcrepe

from .device import DEVICE

SR = 16000
HOP = 160  # 10ms
FRAME = HOP / SR
# torchcrepe 第 0 格对应的音分（它的 convert.bins_to_cents 里的常数）。不直接调那个函数：它会加随机抖动
CENTS_BIN0 = 1997.3794084376191


def loudness(y: np.ndarray, sr: int) -> np.ndarray:
    """逐帧音量（dB），和 pitch_track 的帧对齐"""
    rms = librosa.feature.rms(y=y, frame_length=1024, hop_length=int(sr * FRAME))[0]
    return 20 * np.log10(rms + 1e-6)


def runs(mask: np.ndarray) -> np.ndarray:
    """连续为真的各段 [[起始帧, 结束帧), ...]"""
    return np.flatnonzero(np.diff(np.concatenate([[0], mask.astype(int), [0]]))).reshape(-1, 2)


def _viterbi(probs: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
    """torchcrepe 的 viterbi 解码，音高改用路径所在格附近（±4 格）的概率加权平均。

    torchcrepe 自带的解码把音高量化到 20 音分一格，再加 ±20 音分的随机抖动（convert.dither）：
    同一段音频每次跑出的音高都不一样，按阈值判断的后处理（vocal.refine）结果跟着变。
    """
    bins, _ = torchcrepe.decode.viterbi(probs)
    idx = bins[:, None, :] + torch.arange(-4, 5, device=bins.device)[None, :, None]
    inside = (idx >= 0) & (idx < probs.shape[1])
    idx = idx.clamp(0, probs.shape[1] - 1)
    weight = probs.gather(1, idx).clamp(min=0) * inside  # 音域外的格是 -inf
    weight[:, 4] += 1e-6  # 全为 0 时退回路径所在格
    cents = (weight * (torchcrepe.CENTS_PER_BIN * idx + CENTS_BIN0)).sum(1) / weight.sum(1)
    return bins, torchcrepe.convert.cents_to_frequency(cents)


def pitch_track(y: np.ndarray, sr: int, fmin: float = 50.0, fmax: float = 1500.0) -> tuple[np.ndarray, np.ndarray]:
    """返回每 10ms 一帧的 (midi 音高, 置信度)。"""
    y16 = librosa.resample(y, orig_sr=sr, target_sr=SR) if sr != SR else y
    audio = torch.from_numpy(y16.astype(np.float32))[None]
    with torch.no_grad():
        freq, periodicity = torchcrepe.predict(
            audio, SR, HOP, fmin, fmax, model="full", decoder=_viterbi,
            return_periodicity=True, batch_size=2048, device=DEVICE,
        )
    freq = freq[0].cpu().numpy()
    periodicity = periodicity[0].cpu().numpy()
    periodicity = scipy.ndimage.median_filter(periodicity, 3)
    midi = librosa.hz_to_midi(np.maximum(freq, 1.0))
    return midi, periodicity


def estimate_tuning(midi: np.ndarray, voiced: np.ndarray) -> float:
    """整体音准偏移（半音），用圆周平均避免 ±0.5 处的跳变。"""
    frac = midi[voiced] - np.round(midi[voiced])
    if len(frac) == 0:
        return 0.0
    angle = np.angle(np.mean(np.exp(2j * np.pi * frac)))
    return float(angle / (2 * np.pi))
