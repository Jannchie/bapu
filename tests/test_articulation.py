from dataclasses import replace
from itertools import pairwise

import numpy as np

from bapu import alphatex, tab
from bapu.articulation import Contour, annotate
from bapu.melody import FRAME
from bapu.notes import Note


def contour(points, end, attacks=(), silent=()):
    """points：[(秒, 音高)] 折线"""
    t = np.arange(int(end / FRAME)) * FRAME
    midi = np.interp(t, *zip(*points))
    onset, db = np.zeros(len(t)), np.full(len(t), -15.0)
    for a in attacks:
        onset[int(a / FRAME)] = 3
    for a, b in silent:
        db[int(a / FRAME):int(b / FRAME)] = -70
    return Contour(midi, np.ones(len(t)), onset, db)


def pair(a=60, b=62):
    return [Note(0, 0.5, a), Note(0.5, 1.0, b)]


def test_fast_change_is_legato_and_slow_is_slide():
    assert annotate(pair(), contour([(0, 60), (0.49, 60), (0.52, 62), (1, 62)], 1))[0].link == "legato"
    assert annotate(pair(), contour([(0, 60), (0.42, 60), (0.6, 62), (1, 62)], 1))[0].link == "slide"


def test_new_attack_or_silence_is_not_linked():
    shape = [(0, 60), (0.42, 60), (0.6, 62), (1, 62)]
    assert annotate(pair(), contour(shape, 1, attacks=[0.51]))[0].link is None
    assert annotate(pair(), contour(shape, 1, silent=[(0.48, 0.53)]))[0].link is None


def test_scoop_belongs_to_next_note():
    # 同一个音唱两遍，第二遍从下面推上来：是后一个的滑入，不是前一个的滑出
    c = contour([(0, 60), (0.47, 60), (0.52, 57.5), (0.57, 57.5), (0.68, 60), (1, 60)], 1, attacks=[0.5])
    a, b = annotate(pair(60, 60), c)
    assert a.slide_out is None and b.slide_in == "below"


def test_fall_and_vibrato():
    fall = contour([(0, 60), (0.42, 60), (0.52, 56)], 0.53)
    assert annotate([Note(0, 0.5, 60)], fall)[0].slide_out == "down"
    c = contour([(0, 60), (2, 60)], 2)
    assert not annotate([Note(0, 2, 60)], c)[0].vibrato
    c = replace(c, midi=c.midi + 0.5 * np.sin(2 * np.pi * 6 * np.arange(len(c)) * FRAME))
    assert annotate([Note(0, 2, 60)], c)[0].vibrato


def test_linked_notes_share_a_string():
    # 64→67 平时 1 弦 0→3 或换弦都行；连着的每一对都要在同一根弦上，滑音不能碰空弦
    pitches = [64, 67, 69, 72, 71, 67, 64, 62, 59, 64, 55, 57]
    events = [tab.TabEvent(i * 3, i * 3 + 3, (p,), link="slide" if i % 2 == 0 else None) for i, p in enumerate(pitches)]
    tab.assign_fingering(events, tab.GUITAR)
    linked = 0
    for a, b in pairwise(events):
        if a.link:
            linked += 1
            (s, f), (t, g) = a.fingering[0], b.fingering[0]
            assert s == t and f > 0 and g > 0
    assert linked >= 5


def test_effects_go_on_the_right_segment():
    e = tab.TabEvent(0, 60, (64,), link="slide", slide_in="below", vibrato=True)
    assert alphatex._effects(e, first=True, last=False) == "sib v"
    assert alphatex._effects(e, first=False, last=True) == "v sl"


def test_up_and_back_is_a_bend_only_on_guitar():
    notes = [Note(0, 0.5, 65), Note(0.5, 1, 67), Note(1, 1.5, 65)]
    c = contour([(0, 65), (0.42, 65), (0.58, 67), (0.92, 67), (1.08, 65), (1.5, 65)], 1.5)
    assert [n.link for n in annotate(notes, c, bends=True)] == ["bend", "bend", None]
    assert "bend" not in [n.link for n in annotate(notes, c)]


def test_walking_up_from_the_previous_note_is_not_a_scoop():
    c = contour([(0, 60), (0.55, 60), (0.65, 63), (1, 63)], 1)
    assert annotate([Note(0, 0.4, 60), Note(0.6, 1, 63)], c)[1].slide_in is None


def test_bent_notes_keep_the_finger_where_it_was():
    line = [(0, 6, 65), (6, 12, 67), (12, 18, 65)]
    marks = {0: Note(0, 1, 65, link="bend"), 6: Note(1, 2, 67, link="bend"), 12: Note(2, 3, 65)}
    events = tab.line_events(line, tab.GUITAR, marks)
    tab.assign_fingering(events, tab.GUITAR)
    assert len({e.fingering for e in events}) == 1
    assert [len(e.held) for e in events] == [0, 1, 1]  # 没有重新拨，谱上不再写品格
    assert [(e.bend, e.bend_to) for e in events] == [(0, 2), (2, 0), (0, 0)]
    assert alphatex._effects(events[0], first=True, last=True) == "be (0 0 45 0 60 4)"
    assert alphatex._effects(events[1], first=True, last=True) == "be (0 4 45 4 60 0)"


def test_bend_too_high_is_written_as_a_slide():
    events = tab.line_events([(0, 6, 60), (6, 12, 65)], tab.GUITAR, {0: Note(0, 1, 60, link="bend")})
    assert events[0].link == "slide" and events[1].bend == 0
