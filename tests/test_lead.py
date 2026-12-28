import numpy as np

from bapu import lead
from bapu.articulation import Contour
from bapu.melody import FRAME


def listened(points, end, picks=(), bumps=()):
    """points：[(秒, 音高)] 折线；picks：拨弦，bumps：频谱变了但没有拨弦的声音"""
    t = np.arange(int(end / FRAME)) * FRAME
    pick, onset = np.zeros(len(t)), np.zeros(len(t))
    for a in picks:
        pick[int(a / FRAME)] = onset[int(a / FRAME)] = 3
    for a in bumps:
        onset[int(a / FRAME)] = 3
    midi = np.interp(t, *zip(*points, strict=True))
    return Contour(midi, np.ones(len(t)), pick, np.full(len(t), -15.0)), onset


def test_vibrato_is_one_note():
    c, onset = listened([(0, 60), (2, 60)], 2, picks=[0], bumps=[1])
    c.midi = c.midi + 0.6 * np.sin(2 * np.pi * 6 * np.arange(len(c)) * FRAME)
    assert [n.pitch for n in lead.transcribe(c, onset)] == [60]


def test_passing_note_is_kept_and_repick_splits():
    c, onset = listened([(0, 60), (0.5, 60), (0.51, 62), (0.6, 62), (0.61, 60), (2, 60)], 2, picks=[0, 1.2])
    notes = lead.transcribe(c, onset)
    assert [n.pitch for n in notes] == [60, 62, 60, 60]
    assert abs(notes[3].onset - 1.2) < 0.02


def test_the_way_between_two_notes_is_not_a_note():
    c, onset = listened([(0, 60), (0.5, 60), (0.52, 62), (0.58, 62), (0.6, 64), (1, 64)], 1)
    assert [n.pitch for n in lead.transcribe(c, onset)] == [60, 64]
