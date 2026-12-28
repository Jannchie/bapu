import numpy as np
import pytest

from bapu import guitar
from bapu.notes import Note

SR = 44100


def _loud(seconds: float, silent_from: float | None = None) -> np.ndarray:
    y = np.sin(np.arange(int(seconds * SR)) / 20).astype(np.float32)
    if silent_from is not None:
        y[int(silent_from * SR):] = 0
    return y


def _never(y: np.ndarray, sr: int) -> list[Note]:
    raise AssertionError("没有失控，不该用别的方法")


def test_tidy_keeps_a_playable_part_and_drops_doubles_and_silence():
    chord = [Note(0.5, 1, p) for p in (45, 52, 57)]
    doubled = [Note(0.51, 1, p) for p in (45, 52, 57)]
    after = [Note(3.5, 4, 60), Note(9, 9.5, 60)]  # 无声处、录音结束以后
    assert guitar._tidy(chord + doubled + after, _loud(4, silent_from=2), SR, _never) == chord


@pytest.mark.parametrize("junk", [
    [Note(6 + i * 0.04, 6.03 + i * 0.04, 59) for i in range(40)],  # 同一个音重复个不停
    [Note(6, 9, p) for p in range(40, 70)],  # 一瞬间几十个音
])
def test_tidy_replaces_only_the_runaway_segment(junk: list[Note]):
    good, better, elsewhere = Note(1, 2, 50), Note(7, 8, 55), Note(2, 3, 55)
    assert guitar._tidy([good, *junk], _loud(10), SR, lambda y, sr: [elsewhere, better]) == [good, better]
