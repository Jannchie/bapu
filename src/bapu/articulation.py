"""从主唱的音高曲线认出奏法：连奏（击弦、勾弦）、滑音、滑入、滑出、颤音。

音符转写只给起止和音高，唱的时候怎么从一个音走到下一个音要回到 CREPE 曲线上看。
两个音之间声音没断、没有重新咬字、音高确实从前一个走到后一个，才算连着：走得快是击弦 / 勾弦，走得慢是滑音。
只标听得出来的，拿不准就不标：谱上多一个假的滑音比少一个更碍事。
"""

from dataclasses import dataclass, field, replace
from itertools import pairwise
from pathlib import Path

import numpy as np

from .melody import FRAME, runs
from .notes import MAX_BEND, Note

NEAR = 0.5  # 离目标音高这么多半音以内算到了
SEARCH = 0.16  # 换音处在音符边界前后这么多秒里找（量化、手改过的边界和实际换音有出入）
ARRIVE = 0.22  # 滑音可以走到后一个音开始后这么多秒才到（后一个音很短时到它结束为止）
BREAK_DB = 9.0  # 换音处音量掉这么多分贝就是断开了
ATTACK = 1.0  # 起音强度到这么多就是重新咬字（拨弦），不是连奏；和 vocal.RefineParams.step_onset 同一个标准
SLIDE_TIME = 0.08  # 音高走这么多秒以上听着是滑过去的，更快的是击弦 / 勾弦
MAX_HAMMER = 4  # 击弦、勾弦最多跨几个半音（一根弦上手指够得着）
MAX_SLIDE = 7  # 滑音最多跨几个半音，再远的写成前一个音滑出
MIN_BEND_IN = 1.5  # 滑入：起点离目标至少这么多半音
MIN_FALL = 2.0  # 滑出：收尾离本音至少这么多半音
VIBRATO_RATE = (4.0, 8.5)  # Hz
VIBRATO_DEPTH = 0.45  # 峰到峰，半音
VIBRATO_MIN = 0.4  # 秒，再短听不出颤音


@dataclass
class Contour:
    """主唱逐帧（melody.FRAME）的音高（已减整体音准偏移）、置信度、起音强度（vocal.onset_envelope）和音量（dB）。"""

    midi: np.ndarray
    conf: np.ndarray
    onset: np.ndarray
    db: np.ndarray
    _shifted: dict[int, np.ndarray] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        n = min(map(len, (self.midi, self.conf, self.onset, self.db)))
        self.midi, self.conf, self.onset, self.db = (x[:n] for x in (self.midi, self.conf, self.onset, self.db))
        self.voiced = (self.conf > 0.5) & (self.db > np.percentile(self.db, 95) - 30)

    def __len__(self) -> int:
        return len(self.midi)

    def save(self, path: Path) -> None:
        np.savez_compressed(path, **{k: getattr(self, k).astype(np.float32) for k in ("midi", "conf", "onset", "db")})

    @classmethod
    def load(cls, path: Path, tuning: float = 0.0) -> "Contour | None":
        """tuning：存的时候还没减的音准偏移。没存过，或是只存了音高的旧文件，返回 None"""
        if not path.exists():
            return None
        with np.load(path) as f:
            if "onset" not in f:
                return None
            return cls(f["midi"].astype(float) - tuning, f["conf"], f["onset"], f["db"])

    def shifted(self, octaves: int) -> np.ndarray:
        """整条曲线低 octaves 个八度。移得一样的给同一个数组"""
        if octaves not in self._shifted:
            self._shifted[octaves] = self.midi - 12 * octaves
        return self._shifted[octaves]


def annotate(notes: list[Note], c: Contour, bends: bool = False) -> list[Note]:
    """返回标好奏法的音符（新的一份，按起音排序）。bends：吉他，滑上去又滑回原来的音算推弦再放回。
    只差半音的分不清快慢，认不出来，要靠 Options.link_overrides。"""
    notes = [replace(n, link=None, slide_in=None, slide_out=None, vibrato=False)
             for n in sorted(notes, key=lambda n: n.onset)]
    curves = [_curve(n, c) for n in notes]
    for k, (a, b) in enumerate(pairwise(notes)):
        a.link = _link(a, b, curves[k], curves[k + 1], c)
    if bends:
        for a, b, back in zip(notes, notes[1:], notes[2:], strict=False):
            if a.link == b.link == "slide" and a.pitch == back.pitch and 0 < b.pitch - a.pitch <= MAX_BEND:
                a.link = b.link = "bend"
    for k, n in enumerate(notes):
        prev = notes[k - 1] if k else None
        nxt = notes[k + 1] if k + 1 < len(notes) else None
        if prev is None or not prev.link:
            n.slide_in = _slide_in(n, prev, curves[k], c)
        if not n.link:
            n.slide_out = _slide_out(n, nxt, curves[k], c)
        n.vibrato = _vibrato(n, curves[k], c)
    return notes


def _curve(n: Note, c: Contour) -> np.ndarray:
    """整条曲线按八度移到这个音附近：CREPE 和转写差一个八度时，走向照样能用。"""
    i, j = _frames(n, c)
    v = c.midi[i:j][c.voiced[i:j]]
    return c.shifted(round((float(np.median(v)) - n.pitch) / 12) if len(v) else 0)


def _frames(n: Note, c: Contour) -> tuple[int, int]:
    i = min(int(n.onset / FRAME), len(c))
    return i, min(max(int(n.offset / FRAME), i + 1), len(c))


def _link(a: Note, b: Note, ca: np.ndarray, cb: np.ndarray, c: Contour) -> str | None:
    step = b.pitch - a.pitch
    if not step or abs(step) > MAX_SLIDE or b.onset - a.offset > SEARCH / 2 or ca is not cb:
        return None
    t = b.onset
    lo = int(max((a.onset + a.offset) / 2, t - SEARCH) / FRAME)
    hi = min(int(min(b.offset, t + ARRIVE) / FRAME) + 1, len(c))
    at_a = np.flatnonzero(np.abs(ca[lo:hi] - a.pitch) <= NEAR)
    if not len(at_a):
        return None
    # 从后往前找最后一次离开 a，之后第一次到 b
    for i in at_a[::-1] + lo:
        after = np.flatnonzero(np.abs(ca[i:hi] - b.pitch) <= NEAR)
        if len(after):
            j = int(i + after[0])
            break
    else:
        return None
    if not c.voiced[i:j + 1].all():
        return None
    around = c.db[max(0, i - 8):j + 9]
    if np.median(around) - c.db[max(0, i - 1):j + 2].min() > BREAK_DB:
        return None
    if c.onset[max(0, i - 2):j + 4].max() >= ATTACK:
        return None
    # 半音、全音的 ±NEAR 占掉大半路程，按走过的那一截折算成全程用的时间
    travelled = max(abs(step) - 2 * NEAR, 0.5) / abs(step)
    slow = (j - i) * FRAME / travelled ** 0.5 >= SLIDE_TIME
    return "slide" if slow or abs(step) > MAX_HAMMER else "legato"


def _slide_in(n: Note, prev: Note | None, curve: np.ndarray, c: Contour) -> str | None:
    i, j = _frames(n, c)
    limit = max(0, i - int(0.12 / FRAME))
    if prev is not None:
        limit = max(limit, int((prev.onset + prev.offset) / 2 / FRAME))
    reach = np.flatnonzero((np.abs(curve[i:j] - n.pitch) <= NEAR) & c.voiced[i:j])
    if not len(reach) or reach[0] * FRAME > 0.3:
        return None
    end = i + int(reach[0])
    start = end
    while start > limit and c.voiced[start - 1] and abs(curve[start - 1] - curve[start]) < 1.5:
        start -= 1
    part = curve[start:end + 1]
    if len(part) * FRAME < 0.04:
        return None
    from_below, from_above = n.pitch - float(part.min()), float(part.max()) - n.pitch
    if prev is not None and (start == limit or abs(curve[start] - prev.pitch) <= NEAR):
        # 和前一个音没断开，或者就从它的音高起步：从前一个音走过来的不算，要比两个音都低（高）才是滑入
        from_below -= max(0, n.pitch - prev.pitch)
        from_above -= max(0, prev.pitch - n.pitch)
    if max(from_below, from_above) < MIN_BEND_IN:
        return None
    return "below" if from_below >= from_above else "above"


def _slide_out(n: Note, nxt: Note | None, curve: np.ndarray, c: Contour) -> str | None:
    i, j = _frames(n, c)
    at = np.flatnonzero((np.abs(curve[i:j] - n.pitch) <= NEAR) & c.voiced[i:j])
    if not len(at):
        return None
    start = end = i + int(at[-1])
    limit = min(len(c), j + int(0.2 / FRAME))
    if nxt is not None:
        limit = min(limit, int(nxt.onset / FRAME) + 1)  # 再往后是下一个音的滑入
    while end + 1 < limit and c.voiced[end + 1] and abs(curve[end + 1] - curve[end]) < 1.5:
        end += 1
    if (end - start) * FRAME < 0.06:
        return None
    fall = n.pitch - float(curve[end])
    if abs(fall) < MIN_FALL:
        return None
    # 只是走向下一个音（但重新咬了字）：不是滑出。很远的才写
    if nxt is not None and nxt.onset - n.offset < SEARCH and 0 < (n.pitch - nxt.pitch) * np.sign(fall) <= MAX_SLIDE:
        return None
    return "down" if fall > 0 else "up"


def _vibrato(n: Note, curve: np.ndarray, c: Contour) -> bool:
    i, j = _frames(n, c)
    ok = c.voiced[i:j] & (np.abs(curve[i:j] - n.pitch) < 1.5)
    # 最长的一段连续有声、在音高附近的
    held = runs(ok)
    if not len(held):
        return False
    a, b = max(held.tolist(), key=lambda r: r[1] - r[0])
    if (b - a) * FRAME < VIBRATO_MIN:
        return False
    x = curve[i + a:i + b]
    w = int(0.25 / FRAME) | 1
    trend = np.convolve(np.pad(x, w // 2, mode="edge"), np.ones(w) / w, "valid")
    d = (x - trend)[w // 4: -(w // 4)]
    cross = np.flatnonzero(np.diff(np.sign(d)) != 0)
    if len(cross) < 5:
        return False
    # 要连着颤三个来回：半周期都在颤音的速度范围里、幅度够
    halves = [(q - p, float(np.abs(d[p:q + 1]).max())) for p, q in pairwise(cross)]
    lo, hi = 0.5 / VIBRATO_RATE[1] / FRAME, 0.5 / VIBRATO_RATE[0] / FRAME
    run = 0
    for length, peak in halves:
        run = run + 1 if lo * 0.8 <= length <= hi * 1.2 and 2 * peak >= VIBRATO_DEPTH else 0
        if run >= 5:
            return True
    return False
