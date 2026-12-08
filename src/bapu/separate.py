"""声部分离（audio-separator 上的 RoFormer 模型）。

两步：
  1. BS-Roformer-SW 把混音分成 vocals / drums / bass / guitar / piano / other 六轨
  2. BS-Roformer karaoke 模型再把 vocals 拆成主唱 lead 和和声 backing（backing = vocals - lead）
"""

import logging
from functools import cache
from pathlib import Path

import numpy as np

SR = 44100
# 分出来的每一轨和它的中文名（界面的混音器、下载列表用）
STEM_LABELS = {"vocals": "人声", "lead": "主唱", "backing": "和声", "drums": "鼓", "bass": "贝斯", "guitar": "吉他",
               "piano": "钢琴", "other": "其他"}
STEMS = tuple(STEM_LABELS)
VOCAL_STEMS = ("vocals", "lead", "backing")  # 人声类：vocals 是全部人声，lead + backing = vocals；其余各轨加起来是伴奏
MIX_STEMS = tuple(s for s in STEMS if s not in ("lead", "backing"))  # 加起来就是原曲的那几轨（lead、backing 是 vocals 再拆的）
SIX_STEM_MODEL = "BS-Roformer-SW.ckpt"
KARAOKE_MODEL = "bs_roformer_karaoke_frazer_becruily.ckpt"
MODEL_DIR = Path.home() / ".cache" / "bapu" / "separator"


@cache
def _separator(model: str):
    from audio_separator.separator import Separator

    # normalization_threshold=1：只有削波时才缩放，不单独归一化每一轨，各轨相加仍等于原混音
    s = Separator(log_level=logging.WARNING, model_file_dir=str(MODEL_DIR), sample_rate=SR,
                  normalization_threshold=1.0, use_autocast=True)
    s.load_model(model)
    return s


def _run(model: str, y: np.ndarray) -> dict[str, np.ndarray]:
    """y: (channels, samples) → {stem 小写名: (2, samples)}。"""
    out: dict = _separator(model).separate_numpy(np.ascontiguousarray(y.T), SR)  # type: ignore[assignment]
    return {k.lower(): np.ascontiguousarray(v.T.astype(np.float32)) for k, v in out.items()}


def separate(y: np.ndarray, sr: int) -> dict[str, np.ndarray]:
    """y: (channels, samples)，44.1kHz。返回 STEMS 里的每一轨，形状 (2, samples)。"""
    assert sr == SR, f"需要 {SR}Hz 输入"
    if y.shape[0] == 1:
        y = np.repeat(y, 2, axis=0)
    y = y[:2]
    stems = _run(SIX_STEM_MODEL, y)
    karaoke = _run(KARAOKE_MODEL, stems["vocals"])
    stems["lead"] = karaoke["vocals"]
    stems["backing"] = stems["vocals"] - stems["lead"]
    n = y.shape[1]
    return {k: _fit(stems[k], n) for k in STEMS}


def _fit(x: np.ndarray, n: int) -> np.ndarray:
    if x.shape[1] >= n:
        return x[:, :n]
    return np.pad(x, ((0, 0), (0, n - x.shape[1])))
