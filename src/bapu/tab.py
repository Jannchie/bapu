"""六线谱指法：量化 → 选弦和品。吉他和贝斯共用，调弦由 tuning 参数给出。

指法是经典的动态规划问题：同一个音在吉他上往往有好几个位置，给每个和弦事件枚举所有能按的
「弦 + 品」组合，再用 Viterbi 找总代价最小的一条路径。

Viterbi 的状态是「按法 + 左手把位」：手停在把位 h 时，四根手指够得着 h..h+3 品，
在这个范围里换音不用挪手；只有把位变了才算换把。代价：
  单个按法：把位高低、手指跨度、空弦、需要扩指
  前后切换：换把（挪了就有固定代价）加移动距离；中间有空隙时减半
硬约束（每根弦一个音、跨度不超过 MAX_SPAN 品、弦不交叉）保证结果一定能按。
"""

from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from . import score
from .beats import BeatGrid
from .notes import Note
from .score import TPB

GUITAR = (64, 59, 55, 50, 45, 40)  # 1–6 弦（E4 B3 G3 D3 A2 E2），1 弦最细
BASS = (43, 38, 33, 28)  # 四弦贝斯 G2 D2 A1 E1
MAX_FRET = 22
MAX_SPAN = 4  # 按弦的最高品与最低品之差（4 需要扩指）
HAND = 3  # 不扩指时手指覆盖 h..h+HAND 品
STEP = 3  # 量化网格：十六分音符（TPB=12）
PER_POSITION = 3  # 每个把位保留的候选按法数

# 代价权重：在 GuitarSet 00–04 号吉他手上网格搜索（scripts/eval_guitar.py），05 号测试与真人指法一致率（按段平均）0.50 → 0.60。
# 把位高低几乎不收代价（真人弹独奏常停在中高把位），主要是换把收代价。
W_POSITION = 0.005  # 手的把位每高一品（很小：只在代价相同的按法之间偏向低把位）
W_FAR_OPEN = 0.3  # 手在 5 把位以上时单音用空弦（远离把位的空弦不好止音）
W_SPAN = 0.3  # 手指跨度每一品
W_STRETCH = 1.0  # 扩指（跨度超过 HAND）
W_OPEN = 0.0  # 和弦里每根空弦（不用按）的奖励；搜索结果为 0：真人并不特意多用空弦
W_MOVE = 0.4  # 换把每移动一品
W_SHIFT = 0.5  # 换把的固定代价


Fingering = tuple[tuple[int, int], ...]  # ((弦, 品), ...)，弦从 1 开始


@dataclass
class TabEvent:
    start: int  # 全曲 tick，以 grid.beats[0] 为 0
    end: int
    pitches: tuple[int, ...]
    fingering: Fingering = ()


# ---------------------------------------------------------------- 量化


def quantize(notes: list[Note], grid: BeatGrid, tuning: tuple[int, ...] | None,
             min_dur: float = 0.06) -> list[TabEvent]:
    """多音量化：起音对齐到十六分网格，同一位置的音合成一个和弦事件，持续到下一个事件或音符结束。

    给了 tuning 时音高按八度移进这件乐器的音域；None 表示不是弦乐器（钢琴等），音高原样保留。
    """
    notes = [n for n in notes if n.duration >= min_dur]
    if not notes:
        return []
    on = grid.beat_position(np.array([n.onset for n in notes]))
    off = grid.beat_position(np.array([n.offset for n in notes]))
    on_t = np.round(on * TPB / STEP).astype(int) * STEP
    off_t = np.maximum(np.round(off * TPB / STEP).astype(int) * STEP, on_t + STEP)
    groups: dict[int, list[int]] = {}
    for i, t in enumerate(on_t):
        if t >= 0:
            groups.setdefault(int(t), []).append(i)
    starts = sorted(groups)
    events = []
    for k, t in enumerate(starts):
        idx = groups[t]
        pitches = _fit_range(sorted({notes[i].pitch for i in idx}), tuning)
        if not pitches:
            continue
        end = int(max(off_t[i] for i in idx))
        if k + 1 < len(starts):
            end = min(end, starts[k + 1])
        events.append(TabEvent(t, end, tuple(pitches)))
    return events


def _fit_range(pitches: list[int], tuning: tuple[int, ...] | None) -> list[int]:
    """移进音域（按八度），去重，最多弦数个音（保留最低和最高的）。不是弦乐器（tuning 为 None）时原样返回。"""
    if not tuning:
        return pitches
    lo, hi = min(tuning), max(tuning) + MAX_FRET
    out = set()
    for p in pitches:
        while p < lo:
            p += 12
        while p > hi:
            p -= 12
        out.add(p)
    ps = sorted(out)
    while len(ps) > len(tuning):
        ps.pop(len(ps) // 2)
    return ps


# ---------------------------------------------------------------- 指法


@lru_cache(maxsize=4096)
def candidates(pitches: tuple[int, ...], tuning: tuple[int, ...]) -> list[Fingering]:
    """一个和弦所有能按的组合：每个把位（最低按弦品位）保留代价最低的 PER_POSITION 个。

    只按代价截断的话，代价相同的按法会按枚举顺序被截掉，低把位的按法可能整片丢失，
    Viterbi 就没得选；按把位分组保证每个把位都有候选。
    按不了时（比如两个音只能在同一根弦上），去掉中间的音再试。
    """
    ps = list(pitches)
    while ps:
        found = _enumerate(tuple(ps), tuning)
        if found:
            by_pos: dict[int, list[Fingering]] = {}
            for c in sorted(found, key=static_cost):
                group = by_pos.setdefault(min((f for _, f in c if f > 0), default=0), [])
                if len(group) < PER_POSITION:
                    group.append(c)
            return [c for g in by_pos.values() for c in g]
        ps.pop(len(ps) // 2) if len(ps) > 2 else ps.pop()
    return []


def _enumerate(pitches: tuple[int, ...], tuning: tuple[int, ...]) -> list[Fingering]:
    options = [[(s + 1, p - open_) for s, open_ in enumerate(tuning) if 0 <= p - open_ <= MAX_FRET] for p in pitches]
    out: list[Fingering] = []

    def rec(i: int, used: set[int], chosen: list[tuple[int, int]]) -> None:
        if i == len(pitches):
            frets = [f for _, f in chosen if f > 0]
            if not frets or max(frets) - min(frets) <= MAX_SPAN:
                out.append(tuple(sorted(chosen)))
            return
        for s, f in options[i]:
            if s in used:
                continue
            frets = [x for _, x in chosen if x > 0] + ([f] if f > 0 else [])
            if frets and max(frets) - min(frets) > MAX_SPAN:
                continue
            used.add(s)
            chosen.append((s, f))
            rec(i + 1, used, chosen)
            chosen.pop()
            used.remove(s)

    rec(0, set(), [])
    # 和弦里音高从低到高，弦号应从大到小（低音在粗弦上），否则两根弦交叉，手指没法按
    return [c for c in out if _uncrossed(c, tuning)]


def _uncrossed(fing: Fingering, tuning: tuple[int, ...]) -> bool:
    by_pitch = sorted(((tuning[s - 1] + f, s) for s, f in fing))
    strings = [s for _, s in by_pitch]
    return all(a > b for a, b in zip(strings, strings[1:]))


def hand_positions(fing: Fingering) -> range:
    """手可以停的把位 h（食指所在品）。全是空弦时手停在哪都行。"""
    frets = [f for _, f in fing if f > 0]
    if not frets:
        return range(1, MAX_FRET - HAND + 1)
    lo, hi = min(frets), max(frets)
    return range(max(1, hi - HAND), lo + 1) if hi - lo <= HAND else range(lo, lo + 1)


def static_cost(fing: Fingering) -> float:
    frets = [f for _, f in fing if f > 0]
    cost = W_OPEN * (len(fing) - len(frets)) if len(fing) > 1 else 0.0  # 单音不奖励空弦
    if frets:
        span = max(frets) - min(frets)
        cost += W_SPAN * span + (W_STRETCH if span > HAND else 0.0)
    return cost


def state_cost(fing: Fingering, h: int) -> float:
    """按法在把位 h 上的代价：按法本身 + 把位高低。"""
    far_open = len(fing) == 1 and fing[0][1] == 0 and h >= 5
    return static_cost(fing) + W_POSITION * h + (W_FAR_OPEN if far_open else 0.0)


def assign_fingering(events: list[TabEvent], tuning: tuple[int, ...]) -> None:
    """Viterbi，状态为（按法, 把位）。原地写入 event.fingering；按不了的事件去掉。"""
    events[:] = [e for e in events if candidates(e.pitches, tuning)]
    if not events:
        return
    # 每个事件的状态：(按法下标, 把位, 单个按法代价)
    states = []
    for e in events:
        cands = candidates(e.pitches, tuning)
        states.append([(i, h, state_cost(c, h)) for i, c in enumerate(cands) for h in hand_positions(c)])
    cost = np.array([c for *_, c in states[0]])
    back: list[np.ndarray] = []
    for k in range(1, len(events)):
        prev_h = np.array([h for _, h, _ in states[k - 1]])
        cur_h = np.array([h for _, h, _ in states[k]])
        move = np.abs(cur_h[:, None] - prev_h[None, :])
        trans = W_MOVE * move + W_SHIFT * (move > 0)
        # 中间空一拍以上，手有时间挪：换把代价减半
        if (events[k].start - events[k - 1].end) / TPB >= 1:
            trans = trans * 0.5
        total = trans + cost[None, :]
        arg = total.argmin(1)
        back.append(arg)
        cost = total[np.arange(len(cur_h)), arg] + np.array([c for *_, c in states[k]])
    j = int(cost.argmin())
    for k in range(len(events) - 1, -1, -1):
        events[k].fingering = candidates(events[k].pitches, tuning)[states[k][j][0]]
        if k > 0:
            j = int(back[k - 1][j])


def line_events(line: list[tuple[int, int, int]], tuning: tuple[int, ...] | None) -> list[TabEvent]:
    """单音旋律（score.quantize_line 的结果，和简谱、五线谱同一份）→ 事件。

    起止原样保留（可能在三连音网格上），乐谱里的节奏才和简谱一致。
    """
    return [TabEvent(start, end, tuple(_fit_range([pitch], tuning))) for start, end, pitch in line]
