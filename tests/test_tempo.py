import numpy as np
import pytest

from bapu.beats import tempo_of
from bapu.pipeline import Options, _rescale_beats, _speed


def test_rescale_beats_any_ratio():
    b = np.array([0.0, 1.0, 2.0, 3.0, 4.0])
    assert np.allclose(_rescale_beats(b, 2), np.arange(0, 4.01, 0.5))
    assert np.allclose(_rescale_beats(b, 0.5), [0, 2, 4])
    assert np.allclose(_rescale_beats(b, 1.5), np.arange(0, 4.01, 2 / 3))


def test_speed_from_bpm():
    assert tempo_of(np.arange(0, 10, 0.5)) == pytest.approx(120)
    assert _speed(120, Options(bpm=240)) == pytest.approx(2)
    assert _speed(120, Options(bpm=122)) == 1  # 差得不多：拍子不动，只改谱上的数
    assert _speed(95, Options(bpm=100)) == 1  # 不是简单比例：不凭空插拍
    assert _speed(120, Options(bpm=180)) == pytest.approx(1.5)
    assert _speed(120, Options(bpm=175)) == pytest.approx(1.5)
    assert _speed(76, Options(bpm=152)) == pytest.approx(2)
    assert _speed(120, Options(bpm=40)) == pytest.approx(1 / 3)
    assert _speed(120, Options(tempo_factor=0.5)) == 0.5
    with pytest.raises(ValueError):
        _speed(120, Options(bpm=5))
