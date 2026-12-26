"""节拍与小节分析：beat_this 出拍点和强拍，再整理成节拍网格并逐小节定位小节线。"""

from dataclasses import dataclass, field
from functools import cache

import numpy as np
from beat_this.inference import Audio2Beats

from .device import DEVICE


def tempo_of(beats: np.ndarray) -> float:
    """一串拍点的速度（BPM）：拍长的中位数换算，不到两拍时按 120。"""
    return float(60.0 / np.median(np.diff(beats))) if len(beats) > 1 else 120.0


@dataclass
class BeatGrid:
    beats: np.ndarray  # 每一拍的时间（秒），头尾已补齐到覆盖整段音频
    beats_per_bar: int  # 名义拍号（每小节几拍）
    bar_starts: np.ndarray = field(default_factory=lambda: np.array([0]))  # 每小节第一拍在 beats 中的下标
    nominal_tempo: float | None = None  # 用户指定的 BPM：谱上照它写，不用实测的中位数

    @property
    def tempo(self) -> float:
        if self.nominal_tempo:
            return float(self.nominal_tempo)
        return tempo_of(self.beats)

    @property
    def beat_in_bar(self) -> np.ndarray:
        """每一拍在小节中的位置（0 为强拍）；第一个小节线之前的弱起拍为负数。"""
        out = np.arange(len(self.beats)) - self.bar_starts[0]
        for i, s in enumerate(self.bar_starts):
            end = self.bar_starts[i + 1] if i + 1 < len(self.bar_starts) else len(self.beats)
            out[s:end] = np.arange(end - s)
        return out

    def bars(self) -> list[tuple[int, int]]:
        """每小节的 [起始拍, 结束拍)。弱起部分不算小节。"""
        starts = list(self.bar_starts) + [len(self.beats) - 1]
        return [(int(a), int(b)) for a, b in zip(starts, starts[1:]) if b > a]

    def beat_position(self, t: np.ndarray | float) -> np.ndarray:
        """把秒换算成以拍为单位的连续位置，拍网格之外按两端的拍长外推。"""
        b = self.beats
        t = np.asarray(t, dtype=float)
        pos = np.interp(t, b, np.arange(len(b), dtype=float))
        head, tail = b[1] - b[0], b[-1] - b[-2]
        pos = np.where(t < b[0], (t - b[0]) / head, pos)
        pos = np.where(t > b[-1], len(b) - 1 + (t - b[-1]) / tail, pos)
        return pos

    def beat_time(self, pos: np.ndarray | float) -> np.ndarray:
        b = self.beats
        pos = np.asarray(pos, dtype=float)
        head, tail = b[1] - b[0], b[-1] - b[-2]
        t = np.interp(pos, np.arange(len(b)), b)
        t = np.where(pos < 0, b[0] + pos * head, t)
        t = np.where(pos > len(b) - 1, b[-1] + (pos - len(b) + 1) * tail, t)
        return t

    def to_dict(self) -> dict:
        return {"beats": self.beats.tolist(), "beats_per_bar": self.beats_per_bar,
                "bar_starts": self.bar_starts.tolist(), "tempo": self.tempo}

    @classmethod
    def from_dict(cls, d: dict) -> "BeatGrid":
        return cls(np.array(d["beats"]), int(d["beats_per_bar"]), np.array(d["bar_starts"], dtype=int))


@cache
def _tracker() -> Audio2Beats:
    return Audio2Beats(checkpoint_path="final0", device=DEVICE, dbn=False)


def track(y_mono: np.ndarray, sr: int) -> tuple[np.ndarray, np.ndarray]:
    beats, downbeats = _tracker()(y_mono, sr)
    return np.asarray(beats, dtype=float), np.asarray(downbeats, dtype=float)


def regularize(beats: np.ndarray) -> np.ndarray:
    """补上漏检的拍、去掉多检的拍，让相邻拍间距接近局部中位数。"""
    if len(beats) < 4:
        return beats
    out = [beats[0]]
    # 拍长看检测到的拍，不看已经输出的：自由节奏段拍子稀，跟着输出走会停在两倍拍长上，之后每隔一拍丢一拍
    gaps = np.diff(beats)
    for i, t in enumerate(beats[1:]):
        period = float(np.median(gaps[max(0, i - 16) : i + 17]))
        gap = t - out[-1]
        if gap < period * 0.6:
            continue
        n = int(round(gap / period))
        if n >= 2:
            out.extend(out[-1] + gap * k / n for k in range(1, n))
        out.append(t)
    return np.asarray(out)


def extend(beats: np.ndarray, duration: float) -> np.ndarray:
    """在音频头尾补拍，保证所有音符都落在网格内。"""
    period_head = float(np.median(np.diff(beats[:9])))
    period_tail = float(np.median(np.diff(beats[-9:])))
    head: list[float] = []
    t = beats[0] - period_head
    while t > -period_head:
        head.insert(0, t)
        t -= period_head
    tail: list[float] = []
    t = beats[-1] + period_tail
    while t < duration + period_tail:
        tail.append(t)
        t += period_tail
    return np.concatenate([head, beats, tail])


def estimate_meter(beats: np.ndarray, downbeats: np.ndarray) -> int:
    if len(downbeats) < 2:
        return 4
    idx = np.unique([int(np.argmin(np.abs(beats - d))) for d in downbeats])
    gaps = np.diff(idx)
    gaps = gaps[(gaps >= 2) & (gaps <= 7)]
    meter = int(np.bincount(gaps).argmax()) if len(gaps) else 4
    # 流行歌 2/4 极少，模型输出两拍一小节时多半是 4/4 的半小节
    return 4 if meter == 2 else meter


def place_bars(
    n_beats: int,
    beats_per_bar: int,
    evidence: np.ndarray,
    irregular_penalty: float = 2.0,
) -> np.ndarray:
    """动态规划逐小节定位小节线。

    允许个别小节长度偏离拍号（段落衔接处的插入小节很常见），但要付代价；
    evidence[i] 越大，第 i 拍越像小节第一拍。
    """
    bpb = beats_per_bar
    lengths = [bpb] + [L for L in (bpb - 2, bpb + 2, bpb - 1, bpb + 1) if 1 <= L <= 8 and L != bpb]
    cost = {L: 0.0 if L == bpb else irregular_penalty * (1.0 if abs(L - bpb) == 2 else 1.3) for L in lengths}
    best = np.full(n_beats, -np.inf)
    prev = np.full(n_beats, -1)
    # 第一个小节线必须出现在前 bpb 拍内（之前是弱起）
    for i in range(min(bpb, n_beats)):
        best[i] = evidence[i]
    for i in range(n_beats):
        if not np.isfinite(best[i]):
            continue
        for L in lengths:
            j = i + L
            if j < n_beats:
                s = best[i] - cost[L] + evidence[j]
                if s > best[j]:
                    best[j], prev[j] = s, i
    # 最后一个小节线在最后 bpb 拍内
    end = max(range(max(0, n_beats - bpb), n_beats), key=lambda i: best[i])
    starts = [end]
    while prev[starts[-1]] >= 0:
        starts.append(int(prev[starts[-1]]))
    return np.array(starts[::-1], dtype=int)


def downbeat_evidence(
    beats: np.ndarray,
    raw_downbeats: np.ndarray,
    beat_chroma: np.ndarray | None = None,
    chroma_weight: float = 0.5,
) -> np.ndarray:
    """每拍作为小节第一拍的证据：模型强拍（±1）+ 该拍和声变化量。"""
    ev = np.full(len(beats), -0.5)
    for d in raw_downbeats:
        i = int(np.argmin(np.abs(beats - d)))
        if abs(beats[i] - d) < 0.1:
            ev[i] = 1.0
    if beat_chroma is not None and len(beat_chroma):
        n = min(len(beat_chroma), len(beats))
        c = beat_chroma[:n] / (np.linalg.norm(beat_chroma[:n], axis=1, keepdims=True) + 1e-9)
        change = np.zeros(len(beats))
        change[1:n] = 1 - np.sum(c[1:] * c[:-1], axis=1)
        active = np.zeros(len(beats), dtype=bool)
        active[:n] = np.linalg.norm(beat_chroma[:n], axis=1) > 0
        change[~active] = 0
        if active.any():
            change[active] -= change[active].mean()
        ev += chroma_weight * change
    return ev


def build_grid(
    beats: np.ndarray,
    raw_downbeats: np.ndarray,
    beats_per_bar: int | None = None,
    beat_chroma: np.ndarray | None = None,
    irregular_penalty: float = 1.5,
) -> BeatGrid:
    """beats 需已经过 regularize + extend；beat_chroma 与 beats 逐拍对齐（可选）。"""
    bpb = beats_per_bar or estimate_meter(beats, raw_downbeats)
    ev = downbeat_evidence(beats, raw_downbeats, beat_chroma)
    return BeatGrid(beats, bpb, place_bars(len(beats), bpb, ev, irregular_penalty))
