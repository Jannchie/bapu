"""拍点整理：补漏拍、去多余的拍，自由节奏段之后要回到原来的拍长。"""

import numpy as np

from bapu.beats import regularize


def test_fills_missing_and_drops_extra() -> None:
    beats = np.arange(0, 20, 0.5)
    noisy = np.sort(np.append(np.delete(beats, 12), 10.1))
    assert np.allclose(regularize(noisy), beats)


def test_tempo_recovers_after_free_section() -> None:
    before, after = np.arange(0, 20, 0.4), np.arange(33, 60, 0.4)
    free = np.array([20.5, 21.3, 23.0, 24.7, 28.1, 29.4, 30.1, 31.9])
    out = regularize(np.concatenate([before, free, after]))
    assert np.isin(after[8:].round(6), out.round(6)).all()
