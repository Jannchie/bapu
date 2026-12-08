"""和弦识别：以拍为单位的音级向量 × 和弦模板，再用 Viterbi 平滑（和弦倾向于在强拍换）。"""

from dataclasses import dataclass

import librosa
import numpy as np

from .beats import BeatGrid
from .notes import Note

NOTE_NAMES = ["C", "Db", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]

# 和弦性质：(后缀, 组成音, 先验权重)
QUALITIES = [
    ("maj", (0, 4, 7), 1.0),
    ("min", (0, 3, 7), 1.0),
    ("7", (0, 4, 7, 10), 0.8),
    ("maj7", (0, 4, 7, 11), 0.8),
    ("min7", (0, 3, 7, 10), 0.8),
    ("sus4", (0, 5, 7), 0.6),
    ("sus2", (0, 2, 7), 0.5),
    ("dim", (0, 3, 6), 0.3),
    ("aug", (0, 4, 8), 0.1),
]


@dataclass
class Chord:
    start: float
    end: float
    root: int | None  # None 表示无和弦
    quality: str
    bass: int | None = None  # 低音与根音不同时为转位（斜线和弦）

    @property
    def label(self) -> str:
        """mir_eval 风格标签，如 C:maj、A:min7/5。"""
        if self.root is None:
            return "N"
        s = f"{NOTE_NAMES[self.root]}:{self.quality}"
        if self.bass is not None and self.bass != self.root:
            s += "/" + _interval_name((self.bass - self.root) % 12)
        return s

    @property
    def symbol(self) -> str:
        """常见写法，如 C、Am7、G/B。"""
        if self.root is None:
            return "N.C."
        suffix = {"maj": "", "min": "m", "7": "7", "maj7": "maj7", "min7": "m7", "sus4": "sus4",
                  "sus2": "sus2", "dim": "dim", "aug": "aug"}[self.quality]
        s = NOTE_NAMES[self.root] + suffix
        if self.bass is not None and self.bass != self.root:
            s += "/" + NOTE_NAMES[self.bass]
        return s

    def to_dict(self) -> dict:
        return {"start": self.start, "end": self.end, "root": self.root, "quality": self.quality,
                "bass": self.bass, "label": self.label, "symbol": self.symbol}


def _interval_name(semitones: int) -> str:
    return {0: "1", 1: "b2", 2: "2", 3: "b3", 4: "3", 5: "4", 6: "b5", 7: "5", 8: "b6", 9: "6", 10: "b7", 11: "7"}[semitones]


def _templates() -> tuple[np.ndarray, list[tuple[int, str]], np.ndarray]:
    mats, labels, priors = [], [], []
    for root in range(12):
        for name, tones, prior in QUALITIES:
            v = np.zeros(12)
            for i, t in enumerate(tones):
                v[(root + t) % 12] = 1.0 if i < 3 else 0.7
            mats.append(v / np.linalg.norm(v))
            labels.append((root, name))
            priors.append(prior)
    return np.array(mats), labels, np.array(priors)


TEMPLATES, LABELS, PRIORS = _templates()


def _bass_templates() -> np.ndarray:
    """低音音级对各和弦的奖励：根音 0.35，其他三和弦音 0.15（转位），七音 0.08。"""
    quality_tones = {q: t for q, t, _ in QUALITIES}
    mats = []
    for root, quality in LABELS:
        v = np.zeros(12)
        for i, t in enumerate(quality_tones[quality]):
            v[(root + t) % 12] = 0.35 if i == 0 else (0.15 if i < 3 else 0.08)
        mats.append(v)
    return np.array(mats)


BASS_TEMPLATES = _bass_templates()


def beat_segments(grid: BeatGrid, per_beat: int = 1) -> np.ndarray:
    """分析单元的起止时间，(n, 2)。"""
    pos = np.arange(0, len(grid.beats) - 1 + 1e-9, 1 / per_beat)
    t = grid.beat_time(pos)
    return np.stack([t[:-1], t[1:]], axis=1)


def notes_chroma(notes: list[Note], segs: np.ndarray) -> np.ndarray:
    """每个单元里各音级的发声时长。"""
    chroma = np.zeros((len(segs), 12))
    starts = segs[:, 0]
    for n in notes:
        i0 = max(0, int(np.searchsorted(starts, n.onset, "right")) - 1)
        i1 = int(np.searchsorted(starts, n.offset, "left"))
        for i in range(i0, min(i1, len(segs))):
            ov = min(n.offset, segs[i, 1]) - max(n.onset, segs[i, 0])
            if ov > 0:
                # 起音在本单元内的音加权更高，残响拖进来的音权重低
                w = ov * (1.5 if segs[i, 0] <= n.onset < segs[i, 1] else 1.0)
                chroma[i, n.pitch % 12] += w * (n.velocity / 100)
    return chroma


def lowest_pitch_class(notes: list[Note], segs: np.ndarray) -> np.ndarray:
    """每个单元中最低发声音的音级分布（按时长加权），(n, 12)。"""
    out = np.zeros((len(segs), 12))
    starts = segs[:, 0]
    by_seg: list[list[Note]] = [[] for _ in range(len(segs))]
    for n in notes:
        i0 = max(0, int(np.searchsorted(starts, n.onset, "right")) - 1)
        i1 = int(np.searchsorted(starts, n.offset, "left"))
        for i in range(i0, min(i1, len(segs))):
            by_seg[i].append(n)
    for i, ns in enumerate(by_seg):
        if not ns:
            continue
        lo = min(n.pitch for n in ns)
        for n in ns:
            if n.pitch <= lo + 2:
                ov = min(n.offset, segs[i, 1]) - max(n.onset, segs[i, 0])
                out[i, n.pitch % 12] += max(ov, 0)
    return out


def audio_chroma(y: np.ndarray, sr: int, segs: np.ndarray) -> np.ndarray:
    hop = 512
    c = librosa.feature.chroma_cqt(y=y, sr=sr, hop_length=hop, bins_per_octave=36)
    times = librosa.frames_to_time(np.arange(c.shape[1]), sr=sr, hop_length=hop)
    out = np.zeros((len(segs), 12))
    for i, (a, b) in enumerate(segs):
        m = (times >= a) & (times < b)
        if m.any():
            out[i] = np.median(c[:, m], axis=1)
    # chroma_cqt 旋转：librosa 的 0 维是 C
    return out


def _normalize_rows(x: np.ndarray) -> np.ndarray:
    return x / (np.linalg.norm(x, axis=1, keepdims=True) + 1e-9)


def recognize(
    grid: BeatGrid,
    harmony: list[Note],
    bass: list[Note],
    chroma: np.ndarray | None = None,
    change_penalty: float = 0.35,
    offbar_penalty: float = 0.25,
) -> list[Chord]:
    """harmony：伴奏的所有音符；bass：低音声部音符；chroma：可选的逐拍音频色度（与 grid 拍对齐）。"""
    segs = beat_segments(grid)
    pc = notes_chroma(harmony + bass, segs)
    low = lowest_pitch_class(bass if bass else harmony, segs)
    energy = pc.sum(1)
    feat = _normalize_rows(pc)
    if chroma is not None:
        feat = _normalize_rows(feat + 0.7 * _normalize_rows(chroma))
    low_n = low / (low.sum(1, keepdims=True) + 1e-9)

    # 观测分数：模板相似度 + 低音奖励（根位最常见，三音/五音在低音是转位，奖励小一些）
    obs = feat @ TEMPLATES.T  # (n, K)
    obs += low_n @ BASS_TEMPLATES.T
    obs += 0.08 * np.log(PRIORS)
    silent = energy < 1e-3 * (np.median(energy[energy > 0]) if (energy > 0).any() else 1)

    n, k = obs.shape
    # 无和弦状态
    obs = np.concatenate([obs, np.where(silent, 1.0, 0.2)[:, None]], axis=1)
    k += 1

    # Viterbi：换和弦有代价，小节中间换代价更高
    beat_in_bar = grid.beat_in_bar[:n]
    half = grid.beats_per_bar // 2 if grid.beats_per_bar % 2 == 0 else 0
    score = obs[0].copy()
    back = np.zeros((n, k), dtype=int)
    for i in range(1, n):
        pen = change_penalty
        if beat_in_bar[i] != 0:
            pen += offbar_penalty * (0.5 if half and beat_in_bar[i] == half else 1.0)
        best_prev = int(np.argmax(score))
        stay = score
        switch = score[best_prev] - pen
        back[i] = np.where(stay >= switch, np.arange(k), best_prev)
        score = np.maximum(stay, switch) + obs[i]
    path = np.zeros(n, dtype=int)
    path[-1] = int(np.argmax(score))
    for i in range(n - 1, 0, -1):
        path[i - 1] = back[i, path[i]]

    chords: list[Chord] = []
    i = 0
    while i < n:
        j = i
        while j + 1 < n and path[j + 1] == path[i]:
            j += 1
        state = path[i]
        if state == k - 1:
            chord = Chord(float(segs[i, 0]), float(segs[j, 1]), None, "")
        else:
            root, quality = LABELS[state]
            bass_pc = int(np.argmax(low[i : j + 1].sum(0))) if low[i : j + 1].sum() > 0 else root
            tones = {(root + t) % 12 for t in dict((q, t) for q, t, _ in QUALITIES)[quality]}
            chord = Chord(float(segs[i, 0]), float(segs[j, 1]), root, quality, bass_pc if bass_pc in tones else root)
        chords.append(chord)
        i = j + 1
    return chords
