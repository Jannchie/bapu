"""吉他转写：吉他分轨（或独奏录音）→ 音符。

METHODS 里每种方法签名相同，scripts/eval_guitar.py 用它们在 GuitarSet 上对比
（05 号吉他手 60 段，起音+音高 F 值 COnP）：
  basic_pitch  0.838（伴奏 0.776，独奏 0.900）
  muscriptor   0.885（伴奏 0.859，独奏 0.911），但音符结束偏早（COnPOff 0.480 对 0.612），
               四分钟的歌要两分多钟。六线谱只用起音和音高，结束位置由下一个音决定，所以默认用它。
MuScriptor 权重在 Hugging Face 上需要登录并同意条款；拿不到时退回 basic-pitch。
"""

import logging
from functools import cache
from typing import Callable

import numpy as np

from . import poly
from .notes import Note

RANGE = (38, 90)  # 标准调弦 E2=40，降调时可到 D2=38
GUITARS = ["clean_electric_guitar", "distorted_electric_guitar", "acoustic_guitar"]


def basic_pitch(y: np.ndarray, sr: int) -> list[Note]:
    lo, hi = RANGE
    notes = poly.to_notes(poly.infer(y, sr), min_pitch=lo, max_pitch=hi, onset_thresh=0.55, frame_thresh=0.35)
    return poly.drop_bleed(notes, y, sr)


@cache
def _muscriptor():
    from muscriptor import TranscriptionModel

    return TranscriptionModel.load_model("medium")


def muscriptor(y: np.ndarray, sr: int) -> list[Note]:
    """MuScriptor（ISMIR 2026，多乐器转写，权重 CC BY-NC 4.0）：限定只输出吉他类乐器。"""
    import torch
    from muscriptor.events import NoteEndEvent

    lo, hi = RANGE
    notes = []
    for ev in _muscriptor().transcribe((torch.from_numpy(np.ascontiguousarray(y, dtype=np.float32)), sr),
                                       instruments=GUITARS):
        if isinstance(ev, NoteEndEvent):
            s = ev.start_event
            if lo <= s.pitch <= hi and ev.end_time > s.start_time:
                notes.append(Note(s.start_time, ev.end_time, s.pitch))
    return sorted(notes, key=lambda n: (n.onset, n.pitch))


METHODS: dict[str, Callable[[np.ndarray, int], list[Note]]] = {
    "basic_pitch": basic_pitch,
    "muscriptor": muscriptor,
}
DEFAULT = "muscriptor"
log = logging.getLogger(__name__)


def transcribe(y: np.ndarray, sr: int, method: str = DEFAULT) -> list[Note]:
    if method == "muscriptor":
        try:
            return muscriptor(y, sr)
        except Exception as e:  # noqa: BLE001  没装、没授权或下载失败
            log.warning("MuScriptor 不可用（%s），吉他改用 basic-pitch", str(e).splitlines()[0][:120])
            return basic_pitch(y, sr)
    return METHODS[method](y, sr)

