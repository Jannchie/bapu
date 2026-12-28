"""从音高曲线扒单音的主音吉他。

通用模型逐个音地猜，主音里容易漏掉一带而过的音，也会把一个长音、一次揉弦写成弹了好几下。
分轨里只有一条旋律时，CREPE 曲线直接给出每一刻的音高：把它切成一段段平稳的音高就是音符，
音和音之间怎么走过去的（滑音、击勾弦、推弦）也留在曲线上（见 articulation）。
"""

from itertools import pairwise

import librosa
import numpy as np

from . import melody, vocal
from .articulation import Contour
from .guitar import RANGE
from .melody import FRAME, runs
from .notes import Note

CHANGE = 2.2  # 换一次音高的代价：揉弦来回不到半音、一次几十毫秒，抵不过它；0.05 秒以上的经过音抵得过
FAR = 1.0  # 一帧离本音再远也只算这么多，否则一两帧跳错的曲线就会切出音来
PICK_BAND = (5000, 12000)  # Hz：拨片碰弦的声音在这里，击弦、勾弦、滑弦没有
PICKED = 0.6  # 这个频段突然变响到全曲 95 分位的这么多倍，就是拨了弦
CONTOUR = "guitar_f0.npz"  # 整条吉他分轨的曲线（已减音准偏移），认奏法用
REST = 0.35  # 有声的帧算休止、无声的帧算在响，都是这个代价
SHORTEST = 0.05  # 秒：再短的不算一个音
REPICK = 2.0  # 起音强度到这么多，同一个音高就是又弹了一次。延迟效果的回声也有起音，但到不了这么强
REPICK_GAP = 0.12  # 秒：两次拨弦至少隔这么久
GLIDE = 0.1  # 秒：比它短、又夹在一低一高两个音中间的，是滑过去的路上，不算音


def listen(y: np.ndarray, sr: int) -> tuple[Contour, np.ndarray]:
    """吉他分轨 → 音高曲线和逐帧起音强度。曲线里的 onset 是拨弦的强度，1 以上算拨了"""
    midi, conf = melody.pitch_track(y, sr)
    midi = midi - melody.estimate_tuning(midi, conf > 0.8)
    return Contour(midi, conf, _picking(y, sr), melody.loudness(y, sr)), vocal.onset_envelope(y, sr)


def _picking(y: np.ndarray, sr: int) -> np.ndarray:
    spec = np.abs(librosa.stft(y, n_fft=512, hop_length=int(sr * FRAME)))
    freq = librosa.fft_frequencies(sr=sr, n_fft=512)
    level = np.log1p(12 * spec[(freq > PICK_BAND[0]) & (freq < PICK_BAND[1])]).mean(0)
    rise = np.convolve(np.maximum(0, np.diff(level, prepend=level[0])), np.ones(2), "same")
    return rise / (np.percentile(rise, 95) + 1e-9) / PICKED


def path(c: Contour) -> np.ndarray:
    """每一帧在哪个音高上，0 是没有声音。整条路径总代价最小（Viterbi）"""
    pitches = np.arange(RANGE[0], RANGE[1] + 1)
    cost = np.where(c.voiced[:, None], np.minimum((c.midi[:, None] - pitches) ** 2, FAR), REST)
    cost = np.hstack([np.where(c.voiced, REST, 0.0)[:, None], cost])
    total, back = cost[0].copy(), np.zeros(cost.shape, np.int16)
    for i in range(1, len(cost)):
        best = int(total.argmin())
        move = total[best] + CHANGE < total
        back[i] = np.where(move, best, np.arange(len(total)))
        total = np.where(move, total[best] + CHANGE, total) + cost[i]
    out = np.zeros(len(cost), int)
    k = int(total.argmin())
    for i in range(len(cost) - 1, -1, -1):
        out[i] = 0 if k == 0 else pitches[k - 1]
        k = int(back[i][k])
    return out


def transcribe(c: Contour, onset: np.ndarray) -> list[Note]:
    """曲线 → 音符。同一个音高中途又有起音的，切成两个音"""
    line = path(c)
    notes = []
    edges = [0, *(np.flatnonzero(np.diff(line)) + 1).tolist(), len(line)]
    for i, j in pairwise(edges):
        if not line[i] or (j - i) * FRAME < SHORTEST:
            continue
        cuts = [i]
        for a, b in runs(onset[i:j] >= REPICK).tolist():
            k = i + a + int(onset[i + a:i + b].argmax())
            if c.onset[max(0, k - 4):k + 5].max() < 1:  # 揉弦、推弦到头也会让频谱变，但没有拨弦的声音
                continue
            if (k - cuts[-1]) * FRAME >= REPICK_GAP and (j - k) * FRAME >= REPICK_GAP:
                cuts.append(k)
        notes += [Note(a * FRAME, b * FRAME, int(line[i])) for a, b in zip(cuts, [*cuts[1:], j], strict=True)]
    return _drop_glides(notes)


def _drop_glides(notes: list[Note]) -> list[Note]:
    out = list(notes)
    for a, n, b in zip(notes, notes[1:], notes[2:], strict=False):
        joined = n.onset - a.offset < FRAME and b.onset - n.offset < FRAME
        if joined and n.duration < GLIDE and (n.pitch - a.pitch) * (b.pitch - n.pitch) > 0:
            out.remove(n)
            a.offset = b.onset = n.onset + n.duration / 2
    return out
