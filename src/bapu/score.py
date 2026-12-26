"""量化：把秒级音符对齐到节拍网格，生成可直接记谱的小节/事件结构。

时间单位用 tick，每拍 12 tick，可以同时精确表示十六分音符（3 tick）和八分三连音（4 tick）。
拍号的分母固定为 4（一拍 = 四分音符）。
"""

from bisect import bisect_right
from collections.abc import Container
from dataclasses import dataclass, field, replace
from typing import Generic, TypeVar

import numpy as np

from .beats import BeatGrid
from .chords import Chord
from .notes import Note

TPB = 12  # ticks per beat
T = TypeVar("T")


@dataclass
class Event(Generic[T]):
    """小节里可以直接记谱的一段：一个音符（或和弦）的一部分，或者休止。

    value 是这一段里响的东西，排版（layout_line）只管切时值，不关心它是什么：
    单音声部是音高（Bar.events 里都是 Event[int]），alphaTex 排乐谱时是 tab.TabEvent。
    """

    start: int  # 小节内 tick
    dur: int  # tick
    value: T | None  # None 为休止
    tie_start: bool = False  # 与下一个事件连音
    tie_end: bool = False  # 与上一个事件连音

    @property
    def pitch(self) -> T | None:
        """单音声部的音高，None 为休止。"""
        return self.value

    @property
    def triplet(self) -> bool:
        """三连音时值（4 或 8 tick）：TPB=12 下只有它们不是 3 的倍数。"""
        return self.dur % 3 != 0

    def to_dict(self) -> dict:
        return {"start": self.start, "dur": self.dur, "pitch": self.value, "tie_start": self.tie_start,
                "tie_end": self.tie_end, "triplet": self.triplet}


@dataclass
class ChordMark:
    start: int  # 小节内 tick
    chord: Chord


@dataclass
class Bar:
    index: int
    start_beat: int  # 在 grid.beats 中的下标
    beats: int  # 本小节拍数
    time: float  # 秒
    pickup: bool = False
    events: dict[str, list[Event[int]]] = field(default_factory=dict)  # 声部名 → 事件
    chords: list[ChordMark] = field(default_factory=list)

    @property
    def ticks(self) -> int:
        return self.beats * TPB


# ---------------------------------------------------------------- 对齐网格


EIGHTH_TOL = 0.07  # 秒：一拍里起音离八分网格都不到这么多时按八分取整，见 _snap_positions


def _grid_err(frac: np.ndarray, k: int) -> np.ndarray:
    """拍内位置离每拍 k 等分网格的距离（拍）。"""
    return np.abs(frac * k - np.round(frac * k)) / k


def _snap_positions(pos: np.ndarray, beat_len: np.ndarray) -> tuple[np.ndarray, set[int]]:
    """逐拍决定用十六分还是三连音网格，返回 (tick 位置, 用三连音网格的拍)。pos 须已排序，beat_len 是各拍长度（秒）。

    十六分网格的拍再看能不能放宽成八分：这一拍里每个起音离八分网格都不到 EIGHTH_TOL 秒、
    放宽后也不和别的音撞在同一 tick 上，就按八分取整。起音检测差几十毫秒，
    按十六分取整会落到拍前一格，长音就成了 3¾ 拍这类只能连音线拼的时值。
    """
    ticks = np.zeros(len(pos), dtype=int)
    tri_beats: set[int] = set()
    beat_idx = np.floor(pos + 1e-6).astype(int)
    beats, starts = np.unique(beat_idx, return_index=True)
    bounds = [*starts, len(pos)]
    groups = [slice(a, z) for a, z in zip(bounds, bounds[1:])]

    def snap(b: int, frac: np.ndarray, step: int) -> np.ndarray:
        return b * TPB + np.round(frac * TPB / step).astype(int) * step

    for b, g in zip(beats, groups):
        frac = pos[g] - b
        tri_off = np.round(frac * 3) % 3 != 0
        use_tri = len(frac) >= 2 and tri_off.any() and _grid_err(frac, 3).sum() < 0.5 * _grid_err(frac, 4).sum()
        ticks[g] = snap(b, frac, 4 if use_tri else 3)
        if use_tri:
            tri_beats.add(int(b))
    # 放宽成八分：按八分取整最多落到前后一拍的拍头，只和相邻两拍的音比是否撞 tick
    for k, (b, g) in enumerate(zip(beats, groups)):
        frac = pos[g] - b
        if b in tri_beats or np.any(_grid_err(frac, 2) * beat_len[np.clip(b, 0, len(beat_len) - 1)] >= EIGHTH_TOL):
            continue
        cand = snap(b, frac, TPB // 2)
        near = {t for j in (k - 1, k + 1) if 0 <= j < len(groups) for t in ticks[groups[j]].tolist()}
        if len(set(cand.tolist())) == len(cand) and near.isdisjoint(cand.tolist()):
            ticks[g] = cand
    return ticks, tri_beats


def quantize_line(
    notes: list[Note], grid: BeatGrid, legato_gap: float = 0.5
) -> tuple[list[tuple[int, int, int]], set[int]]:
    """单音声部量化，返回 ([(起始 tick, 结束 tick, 音高)], 用三连音网格的拍)，tick 以 grid.beats[0] 为 0。

    legato_gap：小于这么多拍的空隙并入前一个音（歌手常常提前收音，记谱时不写这种短休止）。
    """
    if not notes:
        return [], set()
    notes = sorted(notes, key=lambda n: n.onset)
    on_pos = grid.beat_position(np.array([n.onset for n in notes]))
    off_pos = grid.beat_position(np.array([n.offset for n in notes]))
    on_t, tri_beats = _snap_positions(on_pos, np.diff(grid.beats))

    # 同一 tick 上多个音：保留更长的那个
    keep: dict[int, int] = {}
    for i, t in enumerate(on_t):
        if t not in keep or notes[i].duration > notes[keep[t]].duration:
            keep[t] = i
    order = sorted(keep)
    out = []
    for k, t in enumerate(order):
        i = keep[t]
        nxt = order[k + 1] if k + 1 < len(order) else None
        # 结束位置按八分音符取整（休止更好读），但不短于网格的一格。
        # 落在三连音拍中间的改按三连音网格取整，否则那一拍剩下的时值记不出来
        end = int(round(off_pos[i] * 2)) * TPB // 2
        if end % TPB and end // TPB in tri_beats:
            beat = end // TPB
            end = beat * TPB + int(round((off_pos[i] - beat) * 3)) * 4
        end = max(end, t + (4 if t // TPB in tri_beats else 3))
        if nxt is not None:
            if nxt - end < legato_gap * TPB or end > nxt:
                end = nxt
        out.append((int(t), int(end), notes[i].pitch))
    return out, tri_beats


def line_lyrics(notes: list[Note], line: list[tuple[int, int, int]], grid: BeatGrid) -> dict[int, str]:
    """量化后的旋律（quantize_line 的结果）每个音挂的字：起始 tick → 字。

    带字的音找量化后盖住它起点的那个音（同一格上被并掉的音，字也并过去），几个字落在同一个音上就连起来。
    """
    if not line:
        return {}
    starts = np.array([s for s, _, _ in line])
    out: dict[int, str] = {}
    for n in sorted(notes, key=lambda n: n.onset):
        if not n.lyric:
            continue
        tick = float(grid.beat_position(n.onset)) * TPB
        k = max(0, int(np.searchsorted(starts, tick + TPB / 4, side="right")) - 1)  # 量化可能把起点往后挪一点
        out[int(starts[k])] = out.get(int(starts[k]), "") + n.lyric
    return out


def line_marks(notes: list[Note], line: list[tuple[int, int, int]], grid: BeatGrid) -> dict[int, Note]:
    """量化后的每个音是从哪个音符来的（奏法记在音符上）：起始 tick → 音符。

    同一格上被并掉的音不在里面；它前一个音连向的是它，不是留下来的那个，连奏也就去掉。
    """
    notes = sorted(notes, key=lambda n: n.onset)
    if not notes or not line:
        return {}
    pos = np.asarray(grid.beat_position(np.array([n.onset for n in notes]))) * TPB
    out: dict[int, Note] = {}
    index: dict[int, int] = {}
    for start, _, pitch in line:
        near = [i for i in np.flatnonzero(np.abs(pos - start) <= TPB / 2) if notes[i].pitch == pitch]
        if near:
            index[start] = i = min(near, key=lambda i: abs(pos[i] - start))
            out[start] = notes[i]
    starts = [s for s, *_ in line]
    for s, t in zip(starts, starts[1:]):
        if s in out and out[s].link and index.get(t) != index[s] + 1:
            out[s] = replace(out[s], link=None)
    return out


def quantize_chords(chords: list[Chord], grid: BeatGrid) -> list[tuple[int, Chord]]:
    out = []
    for c in chords:
        if c.root is None:
            continue
        t = int(round(float(grid.beat_position(c.start)) * 2)) * TPB // 2
        if out and out[-1][1].symbol == c.symbol:
            continue
        out.append((t, c))
    return out


# ---------------------------------------------------------------- 时值拆分

_ON_BEAT = [4 * TPB, 3 * TPB, 2 * TPB, 3 * TPB // 2, TPB]  # 从拍头开始允许的整拍类时值
_IN_BEAT = [9, 6, 3]  # 拍内：附点八分、八分、十六分
_IN_BEAT_TRI = [8, 4]


def _syncopation(pos: int, remain: int, bar_ticks: int, triplets: Container[int], bar_beat: int) -> int | None:
    """从半拍起的音能不能直接写成跨拍的四分或附点四分（八分-四分-八分这类切分），不在拍头切开连音。

    只跨一个拍线、落在八分网格上，不越过小节，跨进的那一拍不能是三连音拍。
    四拍小节的中线只让四分跨（流行谱里 ♪♩♪ 跨中线很常见），附点四分跨中线就看不出第三拍了。
    """
    beat = pos // TPB
    if pos % TPB != TPB // 2 or bar_beat + beat in triplets or bar_beat + beat + 1 in triplets:
        return None
    durs = (TPB,) if bar_ticks == 4 * TPB and beat == 1 else (3 * TPB // 2, TPB)
    return next((d for d in durs if d <= remain and pos + d <= bar_ticks), None)


def split_duration(start: int, dur: int, bar_ticks: int, triplets: Container[int] = (), bar_beat: int = 0,
                   syncopate: bool = False, rest: bool = False) -> list[int]:
    """把一个事件拆成可记谱的若干段（用连音线相连）。start 为小节内 tick。

    triplets：用三连音网格的拍（全曲拍序号），bar_beat 是这个小节第一拍的序号。
    一个事件可能跨过两种网格的拍，所以逐拍看用哪种时值。
    syncopate：允许切分时值跨拍（见 _syncopation）；音符用，休止仍在拍头切开。
    rest：休止不用附点四分，附点二分只在三拍的小节里用（整小节），让拍子结构看得出来：
    4/4 里写成二分 + 四分、四分 + 八分。
    """
    pieces = []
    pos, remain = start, dur
    while remain > 0:
        in_beat = pos % TPB
        triplet = bar_beat + pos // TPB in triplets
        opts = _IN_BEAT_TRI if triplet else _IN_BEAT
        if in_beat == 0:
            choice = None
            beat = pos // TPB
            for d in _ON_BEAT:
                # 整拍类时值：不越过小节，二分/全音符只从偶数拍起，附点二分只从小节头起
                if d > remain or pos + d > bar_ticks or (d >= 2 * TPB and beat % 2 == 1) or (d == 3 * TPB and pos != 0):
                    continue
                if rest and (d == 3 * TPB // 2 or (d == 3 * TPB and bar_ticks != 3 * TPB)):
                    continue
                # 附点四分在下一拍中间结束，三连音拍没有这个位置；
                # 后面还连着音、整段又在拍头结束时，在拍头切更好读（二分从弱拍起写成两个四分）
                if d == 3 * TPB // 2 and (bar_beat + beat + 1 in triplets or (remain > d and (pos + remain) % TPB == 0)):
                    continue
                choice = d
                break
            if choice is None:
                choice = next((d for d in opts if d <= remain), remain)
        elif syncopate and (sync := _syncopation(pos, remain, bar_ticks, triplets, bar_beat)):
            choice = sync
        else:
            to_beat = TPB - in_beat
            choice = next((d for d in opts if d <= min(remain, to_beat) and (in_beat + d) % (4 if triplet else 3) == 0), None)
            if choice is None:
                choice = min(remain, to_beat)
        pieces.append(choice)
        pos += choice
        remain -= choice
    return pieces


# ---------------------------------------------------------------- 组装小节


def make_bars(grid: BeatGrid) -> list[Bar]:
    bars = []
    first = int(grid.bar_starts[0])
    if first > 0:
        bars.append(Bar(0, 0, first, float(grid.beats[0]), pickup=True))
    for a, b in grid.bars():
        bars.append(Bar(len(bars), a, b - a, float(grid.beats[a])))
    return bars


def _fill(line: list[tuple[int, int, T]], start: int, total: int) -> list[tuple[int, int, T | None]]:
    """补上休止，得到覆盖 [start, total) 的连续序列；伸到范围外面的部分裁掉。"""
    out: list[tuple[int, int, T | None]] = []
    pos = start
    for s, e, p in line:
        s, e = max(s, pos), min(e, total)
        if e <= s:
            continue
        if s > pos:
            out.append((pos, s, None))
        out.append((s, e, p))
        pos = e
    if pos < total:
        out.append((pos, total, None))
    return out


def layout_line(bars: list[Bar], line: list[tuple[int, int, T]], triplet_beats: Container[int]) -> list[list[Event[T]]]:
    """把一条线 [(起始 tick, 结束 tick, 值)] 切进各小节，返回每个小节的事件（和 bars 一一对应），不改 bars。

    tick 以 grid.beats[0] 为 0，和 Bar.start_beat 同一个原点。bars 不必从 0 开始
    （drop_empty_pickup 去掉弱起小节之后就不是）：第一小节之前的内容裁掉。
    """
    bar_starts = [b.start_beat * TPB for b in bars]
    total = bar_starts[-1] + bars[-1].ticks
    seq = _fill(line, bar_starts[0], total)
    events: list[list[Event[T]]] = [[] for _ in bars]
    for s, e, p in seq:
        pos = s
        while pos < e:
            bi = bisect_right(bar_starts, pos) - 1
            bar = bars[bi]
            bar_end = bar_starts[bi] + bar.ticks
            seg_end = min(e, bar_end)
            local = pos - bar_starts[bi]
            pieces = split_duration(local, seg_end - pos, bar.ticks, triplet_beats, bar.start_beat,
                                    syncopate=p is not None, rest=p is None)
            for k, d in enumerate(pieces):
                ev = Event(local, d, p)
                if p is not None:
                    ev.tie_end = pos > s or k > 0
                    ev.tie_start = not (k == len(pieces) - 1 and seg_end == e)
                events[bi].append(ev)
                local += d
            pos = seg_end
    return [_merge_rests(evs, bar.ticks) for evs, bar in zip(events, bars)]


def layout_part(bars: list[Bar], name: str, line: list[tuple[int, int, int]], triplet_beats: Container[int]) -> None:
    """把一个单音声部的量化结果切进各小节，写到 bar.events[name]。"""
    for bar, events in zip(bars, layout_line(bars, line, triplet_beats)):
        bar.events[name] = events


def drop_empty_pickup(bars: list[Bar]) -> list[Bar]:
    """弱起小节里什么都没有时就不要它。"""
    if bars and bars[0].pickup and all(e.pitch is None for evs in bars[0].events.values() for e in evs):
        rest = bars[1:]
        for i, b in enumerate(rest):
            b.index = i
        return rest
    return bars


def _merge_rests(events: list[Event[T]], bar_ticks: int) -> list[Event[T]]:
    """整小节休止合并为一个；拍内相邻的休止合并（合并后仍须是可记谱的时值）。"""
    if events and all(e.value is None for e in events):
        return [Event(0, bar_ticks, None)]
    out: list[Event[T]] = []
    for e in events:
        prev = out[-1] if out else None
        if (
            prev is not None and prev.value is None and e.value is None and not prev.triplet and not e.triplet
            and prev.start // TPB == (e.start + e.dur - 1) // TPB
            and prev.dur + e.dur in (TPB, 9, 6)
            and (prev.dur + e.dur != 9 or prev.start % TPB == 0)
        ):
            prev.dur += e.dur
        else:
            out.append(e)
    return out


def layout_chords(bars: list[Bar], chords: list[tuple[int, Chord]]) -> None:
    bar_starts = [b.start_beat * TPB for b in bars]
    for t, c in chords:
        bi = int(np.searchsorted(bar_starts, t, "right")) - 1
        if 0 <= bi < len(bars):
            bars[bi].chords.append(ChordMark(t - bar_starts[bi], c))

