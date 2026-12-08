"""调性分析：音级分布与调式模板做相关，再用主和弦/尾音证据区分关系大小调。"""

from dataclasses import dataclass

import numpy as np

from .notes import Note

# 模板以主音为 0。Albrecht & Shanahan (2013) 与 Temperley (2001) 的平均，对流行音乐比 Krumhansl 稳定
_AS_MAJOR = np.array([0.238, 0.006, 0.111, 0.006, 0.137, 0.094, 0.016, 0.214, 0.009, 0.080, 0.008, 0.081])
_AS_MINOR = np.array([0.220, 0.006, 0.104, 0.123, 0.019, 0.103, 0.012, 0.214, 0.062, 0.022, 0.061, 0.052])
_TP_MAJOR = np.array([5.0, 2.0, 3.5, 2.0, 4.5, 4.0, 2.0, 4.5, 2.0, 3.5, 1.5, 4.0])
_TP_MINOR = np.array([5.0, 2.0, 3.5, 4.5, 2.0, 4.0, 2.0, 4.5, 3.5, 2.0, 1.5, 4.0])


def _norm(v: np.ndarray) -> np.ndarray:
    v = v - v.mean()
    return v / (np.linalg.norm(v) + 1e-12)


MAJOR = _norm(_norm(_AS_MAJOR) + _norm(_TP_MAJOR))
MINOR = _norm(_norm(_AS_MINOR) + _norm(_TP_MINOR))

MAJOR_NAMES = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]
MINOR_NAMES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "G#", "A", "Bb", "B"]


@dataclass
class Key:
    tonic: int  # 0-11，C=0
    mode: str  # "major" | "minor"
    confidence: float

    @property
    def name(self) -> str:
        names = MAJOR_NAMES if self.mode == "major" else MINOR_NAMES
        return names[self.tonic] + ("" if self.mode == "major" else "m")

    @property
    def major_tonic(self) -> int:
        """简谱的“1”所在音级：小调用关系大调的主音（6 为主音的记法）。"""
        return self.tonic if self.mode == "major" else (self.tonic + 3) % 12

    def to_dict(self) -> dict:
        return {"tonic": self.tonic, "mode": self.mode, "name": self.name, "confidence": self.confidence}


def pitch_class_weights(notes: list[Note], weight: float = 1.0) -> np.ndarray:
    hist = np.zeros(12)
    for n in notes:
        hist[n.pitch % 12] += weight * min(n.duration, 2.0)
    return hist


def scores(hist: np.ndarray) -> np.ndarray:
    """返回 (24,) 相关分数：前 12 个大调，后 12 个小调。"""
    h = _norm(hist.astype(float))
    major = [float(np.dot(h, np.roll(MAJOR, k))) for k in range(12)]
    minor = [float(np.dot(h, np.roll(MINOR, k))) for k in range(12)]
    return np.array(major + minor)


def tonic_evidence(melody: list[Note], bass: list[Note], downbeat_times: np.ndarray) -> np.ndarray:
    """哪个音级更像“落脚点”：强拍上的低音、乐句结尾（长音后接休止）的旋律音、全曲最后的音。"""
    ev = np.zeros(12)
    if bass and len(downbeat_times):
        onsets = np.array([n.onset for n in bass])
        for t in downbeat_times:
            i = int(np.argmin(np.abs(onsets - t)))
            if abs(onsets[i] - t) < 0.15:
                ev[bass[i].pitch % 12] += 1.0
    for a, b in zip(melody, melody[1:] + [None]):
        rest = (b.onset - a.offset) if b is not None else 2.0
        if rest > 0.4 and a.duration > 0.3:
            ev[a.pitch % 12] += 1.5
    if melody:
        ev[melody[-1].pitch % 12] += 3.0
    if bass:
        ev[bass[-1].pitch % 12] += 3.0
    return ev / (ev.sum() + 1e-9)


def estimate(
    melody: list[Note],
    bass: list[Note] | None = None,
    harmony: list[Note] | None = None,
    chroma: np.ndarray | None = None,
    downbeat_times: np.ndarray | None = None,
) -> Key:
    bass = bass or []
    hist = pitch_class_weights(melody, 1.0) + pitch_class_weights(bass, 0.7) + pitch_class_weights(harmony or [], 0.3)
    if chroma is not None:
        hist = hist / (hist.sum() + 1e-9) + 0.5 * chroma / (chroma.sum() + 1e-9)
    s = scores(hist)

    # 关系大小调共用同一套音，模板相关分数很接近，用落脚点证据加权区分
    ev = tonic_evidence(melody, bass, downbeat_times if downbeat_times is not None else np.array([]))
    for k in range(12):
        s[k] += 0.25 * ev[k]
        s[12 + k] += 0.25 * ev[k]
    best = int(np.argmax(s))
    ranked = np.sort(s)
    confidence = float(np.clip((ranked[-1] - ranked[-2]) * 5, 0, 1))
    return Key(best % 12, "major" if best < 12 else "minor", confidence)


PC_NAMES = {"C": 0, "C#": 1, "Db": 1, "D": 2, "D#": 3, "Eb": 3, "E": 4, "F": 5, "F#": 6, "Gb": 6, "G": 7,
            "G#": 8, "Ab": 8, "A": 9, "A#": 10, "Bb": 10, "B": 11, "Cb": 11}
