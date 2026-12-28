"""全部声部写成一份 alphaTex 乐谱，前端用 alphaTab 画：每个声部一轨，五线 / 六线 / 简谱随意叠加。

弦乐器轨（人声按吉他、贝斯、吉他）写「品.弦」，alphaTab 由调弦算出音高，五线谱和简谱照样能画；
其他轨（钢琴、其他）没有调弦，写音名，只能显示五线谱和简谱。
单音声部（人声、贝斯）带着三连音的拍一起排，节奏和 analysis.json 的小节事件、简谱、MusicXML 相同。
小节与 analysis.json 一一对应（第 i 小节就是 bars[i]），前端播放光标靠它同步。
"""

import dataclasses
from bisect import bisect_right
from collections.abc import Set
from dataclasses import dataclass

from . import score, tab
from .key import MAJOR_NAMES, Key
from .score import TPB
from .theory import chord_symbol, spell

_C_MAJOR = Key(0, "major", 1.0)
# tick → (alphaTex 时值, 拍子属性)。d：附点；tu 3：三连音（三个占两个的时值）
_DURATIONS = {48: ("1", ""), 36: ("2", "d"), 24: ("2", ""), 18: ("4", "d"), 12: ("4", ""),
              9: ("8", "d"), 6: ("8", ""), 3: ("16", ""), 8: ("4", "tu 3"), 4: ("8", "tu 3")}


@dataclass
class Track:
    id: str  # 声部 id（vocals、bass…），写成轨的短名，前端按它记住选了哪些轨
    name: str  # 显示名
    events: list[tab.TabEvent]
    program: int  # General MIDI 音色；吉他、贝斯类音色在 alphaTab 里五线谱按惯例高八度记
    tuning: tuple[int, ...] | None  # None：不是弦乐器
    clef: str  # alphaTex 谱号：G2 高音、F4 低音
    triplets: Set[int] = frozenset()  # 用三连音网格的拍（全曲拍序号，和 events 的 tick 同一个原点）；单音声部才有
    lyrics: dict[int, str] = dataclasses.field(default_factory=dict)  # 歌词：事件起始 tick → 字（score.line_lyrics）


Event = score.Event[tab.TabEvent]  # 排进小节的一段：value 是它所属的 TabEvent（音高、指法从那里取），None 为休止


def _quote(s: str) -> str:
    return s.replace("\\", "/").replace('"', "'")


def _on_grid(tick: int, bar: score.Bar, triplets: Set[int]) -> bool:
    """小节内的位置在不在它那一拍的网格上：三连音拍每 4 tick 一格，其他拍每 3 tick。"""
    return tick % TPB % (4 if bar.start_beat + tick // TPB in triplets else 3) == 0


def _split_at(events: list[Event], points: list[int], bar: score.Bar, triplets: Set[int]) -> list[Event]:
    """在和弦换的位置把事件切开（音符用连音线连），和弦名才有拍子可挂。

    和弦换在半拍上，落在三连音拍中间时不在网格上，切了记不出来：不切，和弦名由 _chord_marks 挂到盖住它的事件上。
    """
    out = []
    for ev in events:
        cuts = [p for p in points if ev.start < p < ev.start + ev.dur and _on_grid(p, bar, triplets)]
        if not cuts:
            out.append(ev)
            continue
        bounds = [ev.start, *cuts, ev.start + ev.dur]
        pieces = [(a, d) for s, e in zip(bounds, bounds[1:]) for a, d in _pieces(s, e - s, bar, triplets, ev.value is None)]
        for k, (start, dur) in enumerate(pieces):
            out.append(dataclasses.replace(
                ev, start=start, dur=dur,
                tie_end=ev.tie_end if k == 0 else ev.value is not None,
                tie_start=ev.tie_start if k == len(pieces) - 1 else ev.value is not None))
    return out


def _pieces(start: int, dur: int, bar: score.Bar, triplets: Set[int], rest: bool) -> list[tuple[int, int]]:
    out = []
    for d in score.split_duration(start, dur, bar.ticks, triplets, bar.start_beat, rest=rest):
        out.append((start, d))
        start += d
    return out


def _chord_marks(events: list[Event], chords: dict[int, str]) -> dict[int, str]:
    """和弦名挂在哪个事件上（事件起点 → 和弦名）：换和弦时正在响的那个事件，切开之后一般就是从那里起的。"""
    starts = [e.start for e in events]
    end = events[-1].start + events[-1].dur
    return {starts[bisect_right(starts, p) - 1]: name for p, name in sorted(chords.items()) if 0 <= p < end}


def _pitch_name(pitch: int, k: Key) -> str:
    name, octave = spell(pitch, k)
    return f"{name}{octave}"


def _beat_tex(body: str, tick: int, chord: str | None, lyric: str | None = None) -> str:
    """一个拍子：音符或休止 + 时值 + 拍子属性（附点、和弦名、歌词写在同一对花括号里）。"""
    dur, prop = _DURATIONS[tick]
    props = [prop] if prop else []
    if chord:
        props.append(f'ch "{_quote(chord)}"')
    if lyric:
        props.append(f'lyrics "{_quote(lyric)}"')
    return f"{body}.{dur}" + (f"{{{' '.join(props)}}}" if props else "")


# 奏法 → alphaTex 音符属性。击弦和勾弦同一个写法，按音高往上往下显示成 H / P
_LINKS = {"legato": "h", "slide": "sl"}  # 推弦另写，见 _bend
_SLIDE_IN = {"below": "sib", "above": "sia"}
_SLIDE_OUT = {"down": "sod", "up": "sou"}


def _effects(e: tab.TabEvent, first: bool, last: bool) -> str:
    """一个音被切成几段（连音线相连）时，滑入记在第一段，连奏、滑出从最后一段出发，颤音整个音都有。"""
    props = []
    if first and e.slide_in:
        props.append(_SLIDE_IN[e.slide_in])
    if e.vibrato:
        props.append("v")
    if bend := _bend(e, last):
        props.append(bend)
    if last and e.link in _LINKS:
        props.append(_LINKS[e.link])
    elif last and e.slide_out:
        props.append(_SLIDE_OUT[e.slide_out])
    return " ".join(props)


def _bend(e: tab.TabEvent, last: bool) -> str | None:
    """弦推着的高度，单位是四分音。推上去、放回来都在这个音的后四分之一。"""
    start, end = e.bend * 2, (e.bend_to if last else e.bend) * 2
    if not start and not end:
        return None
    return f"be (0 {start} 60 {end})" if start == end else f"be (0 {start} 45 {start} 60 {end})"


def _beat(track: Track, ev: Event, bar_ticks: int, k: Key, chord: str | None) -> str:
    tev = ev.value
    if tev is None:
        # 整小节休止在 5/4 等拍号下不是单一时值，拆开写
        pieces = [ev.dur] if ev.dur in _DURATIONS else score.split_duration(ev.start, ev.dur, bar_ticks, rest=True)
        return " ".join(_beat_tex("r", d, chord if i == 0 else None) for i, d in enumerate(pieces))
    if track.tuning:
        # 按住不动的音（tab.mark_held）只在音的第一段上看；切开后的后几段整个都连过去
        notes = [f"{'-' if ev.tie_end or s in tev.held else f}.{s}" for s, f in sorted(tev.fingering)]
    else:
        notes = [_pitch_name(p, k) + ("{t}" if ev.tie_end else "") for p in sorted(tev.pitches)]
    if effects := _effects(tev, first=not ev.tie_end, last=not ev.tie_start):
        notes = [f"{n}{{{effects}}}" for n in notes]
    # 字挂在音的第一段上（跨小节、跨和弦切开的后几段是连音线连过去的）
    lyric = None if ev.tie_end else track.lyrics.get(tev.start)
    return _beat_tex(notes[0] if len(notes) == 1 else "(" + " ".join(notes) + ")", ev.dur, chord, lyric)


def _track_tex(track: Track, bars: list[score.Bar], k: Key) -> list[str]:
    triplets = track.triplets
    # 每个事件带着自己排进各小节。弱起小节去掉之后 bars 不从 0 开始，那之前的事件由 layout_line 裁掉
    layout = score.layout_line(bars, [(e.start, e.end, e) for e in track.events], triplets)
    staff = "{score tabs numbered}" if track.tuning else "{score numbered}"
    head = [f'\\track "{_quote(track.name)}" "{track.id}"', f"\\staff {staff}"]
    if track.tuning:
        head.append(f"\\tuning ({' '.join(_pitch_name(p, _C_MAJOR) for p in track.tuning)})")
    head.append(f"\\instrument {track.program}")
    bars_tex = []
    prev_beats = None
    for i, (b, laid) in enumerate(zip(bars, layout)):
        meta = [f"\\ks {MAJOR_NAMES[k.major_tonic]}", f"\\clef {track.clef}"] if i == 0 else []
        if b.beats != prev_beats:
            meta.append(f"\\ts ({b.beats} 4)")
        prev_beats = b.beats
        chords = {c.start: chord_symbol(c.chord, k) for c in b.chords}
        events = _split_at(laid, sorted(chords), b, triplets)
        marks = _chord_marks(events, chords)
        beats = [_beat(track, e, b.ticks, k, marks.get(e.start)) for e in events]
        bars_tex.append(" ".join(meta + beats))
    return head + [" |\n".join(bars_tex)]


def write(tracks: list[Track], bars: list[score.Bar], tempo: float, title: str, k: Key) -> str | None:
    """空的轨跳过；全空返回 None。弦乐器轨要先排好指法（tab.assign_fingering）。"""
    tracks = [t for t in tracks if t.events]
    if not tracks:
        return None
    out = [f'\\title "{_quote(title)}"', f"\\tempo {round(tempo)}"]
    for t in tracks:
        out += _track_tex(t, bars, k)
    return "\n".join(out) + "\n"
