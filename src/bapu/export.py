"""导出：MIDI、MusicXML（五线谱）、简谱文本、和弦级数谱。"""

import copy
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

import mido
from music21 import clef, duration, harmony, metadata, meter, note, spanner, stream, tempo, tie
from music21 import key as m21key

from .beats import BeatGrid
from .chords import Chord
from .key import Key
from .notes import Note
from .score import TPB, Bar, Event
from .theory import (
    choose_ref_octave,
    chord_degree,
    chord_symbol,
    fifths,
    jianpu_degree,
    spell,
    spell_chord_root,
)

if TYPE_CHECKING:  # pipeline 引用本模块，这里只在类型标注里用它的 PartSpec
    from .pipeline import PartSpec

MIDI_TPB = 480

# ---------------------------------------------------------------- MIDI


def write_midi(
    path: str | Path,
    grid: BeatGrid,
    parts: Sequence["PartSpec"],
    notes: dict[str, list[Note]],
    quantized: dict[str, list[tuple[int, int, int]]] | None = None,
) -> None:
    """parts 里每个声部一轨（轨名是声部 id，音色是它的 program），音符从 notes 里按 id 取。

    速度曲线跟随原曲的拍点，所以 MIDI 与原音频逐拍对齐，导入 DAW 也能看到小节线。
    quantized 给了某声部的量化结果时用量化位置，否则把秒级音符按拍位置换算。
    """
    mid = mido.MidiFile(ticks_per_beat=MIDI_TPB)
    conductor = mido.MidiTrack()
    mid.tracks.append(conductor)
    beats = grid.beats
    # tick 0 对应 grid.beats[0]；前面若为负时间则整体平移
    events: list[tuple[int, mido.MetaMessage]] = []
    for i in range(len(beats) - 1):
        us = round(float(beats[i + 1] - beats[i]) * 1e6)
        events.append((i * MIDI_TPB, mido.MetaMessage("set_tempo", tempo=max(us, 1))))
    prev_n = None
    for a, b in grid.bars():
        n = b - a
        if n != prev_n:
            events.append((a * MIDI_TPB, mido.MetaMessage("time_signature", numerator=n, denominator=4)))
            prev_n = n
    events.sort(key=lambda x: x[0])
    last = 0
    for t, msg in events:
        conductor.append(msg.copy(time=t - last))
        last = t

    for i, part in enumerate(parts):
        name = part.id
        channel = part.channel if part.channel is not None else (i if i < 9 else i + 1)  # 9 号通道是打击乐，有音高的声部跳过它
        track = mido.MidiTrack()
        mid.tracks.append(track)
        track.append(mido.MetaMessage("track_name", name=part.label.encode("utf-8").decode("latin1") if part.channel is not None else name))
        track.append(mido.Message("program_change", program=part.program, channel=channel))
        msgs: list[tuple[int, int, mido.Message]] = []
        if quantized and name in quantized:
            items = [(s * MIDI_TPB // TPB, e * MIDI_TPB // TPB, p, 90) for s, e, p in quantized[name]]
        else:
            items = []
            for n in notes.get(name, []):
                s = round(float(grid.beat_position(n.onset)) * MIDI_TPB)
                e = round(float(grid.beat_position(n.offset)) * MIDI_TPB)
                items.append((s, max(e, s + 10), n.pitch, n.velocity))
        for s, e, p, v in items:
            if s < 0:
                continue
            msgs.append((s, 1, mido.Message("note_on", note=p, velocity=v, channel=channel)))
            msgs.append((e, 0, mido.Message("note_off", note=p, velocity=0, channel=channel)))
        msgs.sort(key=lambda x: (x[0], x[1]))
        last = 0
        for t, _, msg in msgs:
            track.append(msg.copy(time=t - last))
            last = t
    mid.save(str(path))


# ---------------------------------------------------------------- MusicXML

_M21_KIND = {"maj": "major", "min": "minor", "7": "dominant", "maj7": "major-seventh", "min7": "minor-seventh",
             "sus4": "suspended-fourth", "sus2": "suspended-second", "dim": "diminished", "aug": "augmented"}


def _m21_name(pc: int, k: Key) -> str:
    return spell_chord_root(pc, k).replace("b", "-")


def _chord_symbol(c: Chord, k: Key) -> harmony.ChordSymbol:
    cs = harmony.ChordSymbol(root=_m21_name(c.root, k), kind=_M21_KIND[c.quality])
    if c.bass is not None and c.bass != c.root:
        # 低音用和弦自身的拼写（C# 和弦的三音是 E#，按调号可能拼成 F，music21 会认不出来）
        same = [p for p in cs.pitches if p.pitchClass == c.bass]
        if same:
            cs.bass(same[0])
    cs.writeAsChord = False
    return cs


def _m21_event(ev: Event, k: Key):
    ql = ev.dur / TPB
    d = duration.Duration(quarterLength=ql)
    if ev.pitch is None:
        return note.Rest(duration=d)
    name, octave = spell(ev.pitch, k)
    n = note.Note(name.replace("b", "-") + str(octave), duration=d)
    if ev.tie_start and ev.tie_end:
        n.tie = tie.Tie("continue")
    elif ev.tie_start:
        n.tie = tie.Tie("start")
    elif ev.tie_end:
        n.tie = tie.Tie("stop")
    return n


def _beam(part: stream.Part) -> None:
    """按拍号加符杠。在带拍号的副本上算好再抄回来；个别不规则时值组合 music21 会拒绝，那一小节就不加。"""
    ts = None
    for m in part.getElementsByClass(stream.Measure):
        found = m.getElementsByClass(meter.TimeSignature)
        if found:
            ts = found[0]
        if ts is None or not m.notes:
            continue
        tmp = stream.Measure()
        tmp.insert(0, meter.TimeSignature(ts.ratioString))
        for el in m.notesAndRests:
            tmp.insert(el.offset + m.paddingLeft, copy.deepcopy(el))
        try:
            tmp.makeBeams(inPlace=True)
        except Exception:  # noqa: BLE001, S112
            continue
        for src, dst in zip(tmp.notesAndRests, m.notesAndRests):
            dst.beams = src.beams


def build_score(bars: list[Bar], k: Key, bpm: float, title: str, parts: Sequence["PartSpec"],
                chords_on: str | None, marks: dict[int, Note] | None = None) -> stream.Score:
    """parts 里每个声部一份谱表，谱号用它的 clef（F4 低音，其余高音）；和弦记号写在 chords_on 这个声部上。
    marks：chords_on 声部的奏法（score.line_marks），连奏写成连线，滑音写成滑音线。"""
    score = stream.Score()
    score.insert(0, metadata.Metadata(title=title))
    for pi, spec in enumerate(parts):
        name = spec.id
        part = stream.Part(id=name)
        part.partName = name
        prev_beats = None
        onset, link, last = None, None, None  # 正在响的音的起始 tick；它怎么连到下一个音；它的最后一段
        for bar in bars:
            m = stream.Measure(number=bar.index + (0 if bars[0].pickup else 1))
            if bar is bars[0]:
                m.insert(0, clef.BassClef() if spec.clef == "F4" else clef.TrebleClef())
                m.insert(0, m21key.KeySignature(fifths(k)))
                if pi == 0:
                    m.insert(0, tempo.MetronomeMark(number=round(bpm)))
            if bar.beats != prev_beats and not bar.pickup:
                m.insert(0, meter.TimeSignature(f"{bar.beats}/4"))
                prev_beats = bar.beats
            elif bar.pickup and prev_beats is None:
                nominal = bars[1].beats if len(bars) > 1 else 4
                m.insert(0, meter.TimeSignature(f"{nominal}/4"))
                prev_beats = nominal
                m.padAsAnacrusis()
            if name == chords_on:
                for cm in bar.chords:
                    m.insert(cm.start / TPB, _chord_symbol(cm.chord, k))
            offset = 0.0
            for ev in bar.events.get(name, []):
                el = _m21_event(ev, k)
                m.insert(offset, el)
                if name == chords_on and marks and not ev.tie_end:
                    if link and ev.pitch is not None:
                        part.insert(0, (spanner.Slur if link == "legato" else spanner.Glissando)(last, el))
                    onset = bar.start_beat * TPB + ev.start if ev.pitch is not None else None
                    link = marks[onset].link if onset in marks else None
                last = el
                offset += ev.dur / TPB
            part.append(m)
        _beam(part)
        score.insert(0, part)
    return score


def write_musicxml(path: str | Path, bars: list[Bar], k: Key, bpm: float, title: str,
                   parts: Sequence["PartSpec"], marks: dict[int, Note] | None = None) -> None:
    score = build_score(bars, k, bpm, title, parts, chords_on=parts[0].id if parts else None, marks=marks)
    score.write("musicxml", fp=str(path), makeNotation=False)


# ---------------------------------------------------------------- 简谱文本


def _meter(bars: list[Bar]) -> int:
    counts = [b.beats for b in bars if not b.pickup]
    return max(set(counts), key=counts.count) if counts else 4


def jianpu_ref_octave(bars: list[Bar], part: str, k: Key) -> int:
    pitches = [e.pitch for b in bars for e in b.events.get(part, []) if e.pitch is not None]
    return choose_ref_octave(pitches, k)


def jianpu_text(bars: list[Bar], k: Key, part: str, bpm: float, title: str) -> str:
    """纯文本简谱，一行 4 小节。

    记法：数字后 ' 为高音点、, 为低音点；- 为增时线；_ 前缀表示八分（下划一条），__ 表示十六分；
    . 为附点；~ 为连音线；0 为休止。和弦级数写在 [] 里。
    """
    ref = jianpu_ref_octave(bars, part, k)
    tonic_name = spell(k.major_tonic + 60, k)[0]
    head = [title, f"1={tonic_name}  {_meter(bars)}/4  ♩={round(bpm)}  （{k.name}）", ""]
    cells = []
    for bar in bars:
        tokens = []
        for cm in bar.chords:
            tokens.append(f"[{chord_degree(cm.chord, k)}]")
        for ev in bar.events.get(part, []):
            tokens.append(_jianpu_token(ev, k, ref))
        cells.append(" ".join(tokens))
    lines = []
    for i in range(0, len(cells), 4):
        lines.append("| " + " | ".join(cells[i : i + 4]) + " |")
    return "\n".join(head + lines) + "\n"


def _jianpu_token(ev: Event, k: Key, ref: int) -> str:
    if ev.pitch is None:
        sym = "0"
    else:
        digit, acc, octv = jianpu_degree(ev.pitch, k, ref)
        sym = acc + str(digit) + ("'" * octv if octv > 0 else "," * -octv)
    beats = ev.dur / TPB
    if ev.triplet:
        sym = "3:" + sym
    if beats >= 1:
        whole = int(beats)
        dotted = abs(beats - whole - 0.5) < 1e-6
        rest_sym = " 0" if ev.pitch is None else " -"
        sym = sym + ("." if dotted else "") + rest_sym * (whole - 1)
    elif abs(beats - 0.75) < 1e-6:
        sym = "_" + sym + "."
    elif abs(beats - 0.5) < 1e-6 or abs(beats - 2 / 3) < 1e-6 or abs(beats - 1 / 3) < 1e-6:
        sym = "_" + sym
    else:
        sym = "__" + sym
    if ev.tie_start:
        sym += "~"
    return sym


# ---------------------------------------------------------------- 和弦级数谱


def chord_chart(bars: list[Bar], k: Key, bpm: float, title: str) -> str:
    """一行 4 小节的和弦谱，同时写和弦名与级数。"""
    tonic_name = spell(k.major_tonic + 60, k)[0]
    head = [title, f"Key: {k.name}（1={tonic_name}）  {_meter(bars)}/4  ♩={round(bpm)}", ""]
    names, degrees = [], []
    for bar in bars:
        cs = bar.chords
        sym = " ".join(chord_symbol(c.chord, k) for c in cs) if cs else "%"
        deg = " ".join(chord_degree(c.chord, k) for c in cs) if cs else "%"
        names.append(sym)
        degrees.append(deg)
    lines = []
    for i in range(0, len(bars), 4):
        lines.append("| " + " | ".join(f"{n:<12}" for n in names[i : i + 4]) + " |")
        lines.append("| " + " | ".join(f"{d:<12}" for d in degrees[i : i + 4]) + " |")
        lines.append("")
    return "\n".join(head + lines)
