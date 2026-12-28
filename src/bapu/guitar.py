"""吉他转写：吉他分轨（或独奏录音）→ 音符。

METHODS 里每种方法签名相同，scripts/eval_guitar.py 用它们在 GuitarSet 上对比
（05 号吉他手 60 段，起音+音高 F 值 COnP）：
  basic_pitch  0.838（伴奏 0.776，独奏 0.900）
  muscriptor   0.886（伴奏 0.866，独奏 0.906），但音符结束偏早（COnPOff 0.484 对 0.612）。六线谱只用起音和音高，结束位置由下一个音决定，所以默认用它。
MuScriptor 是逐个 token 往下写的，会失控：不停重复同一个和弦，或一瞬间写出几十个音，无声处也照写。
它默认把上一段（5 秒）没结束的音强行带进下一段，一旦失控就一路传下去，《耀斑》高潮的吉他因此有 77% 是不可能弹的音。
所以各段独立转写，再清理（_tidy）；还在失控的段改用 basic-pitch。
MuScriptor 权重在 Hugging Face 上需要登录并同意条款；拿不到时退回 basic-pitch。
"""

import logging
import sys
from collections.abc import Callable
from contextlib import redirect_stdout
from functools import cache

import numpy as np

from . import poly
from .notes import Note

RANGE = (38, 90)  # 标准调弦 E2=40，降调时可到 D2=38
SEGMENT = 5.0  # 秒：MuScriptor 一段的长度
TOGETHER = 0.03  # 秒：起音这么近算同时
RESTRIKE = 0.07  # 秒：同一个音隔这么短又弹一次，手做不到
CROWD = 10  # 同时响起的音高多于它就不是吉他。两把吉他叠在一轨里会超过六个，所以放宽
RUNAWAY = 0.2  # 一段里不可能的音占到这么多，整段不可信
GUITARS = ["clean_electric_guitar", "distorted_electric_guitar", "acoustic_guitar"]


def basic_pitch(y: np.ndarray, sr: int) -> list[Note]:
    lo, hi = RANGE
    notes = poly.to_notes(poly.infer(y, sr), min_pitch=lo, max_pitch=hi, onset_thresh=0.55, frame_thresh=0.35)
    return poly.drop_bleed(notes, y, sr)


def impossible(notes: list[Note]) -> np.ndarray:
    """哪些音不是手弹得出来的：同时响起太多音高，或同一个音重弹得太快"""
    onset, pitch = np.array([n.onset for n in notes]), np.array([n.pitch for n in notes])
    out = np.zeros(len(notes), bool)
    for i in range(len(notes)):
        near = np.abs(onset - onset[i])
        again = (pitch == pitch[i]) & (near < RESTRIKE)
        out[i] = again.sum() > 1 or len(set(pitch[near < TOGETHER].tolist())) > CROWD
    return out


def audible(notes: list[Note], y: np.ndarray, sr: int) -> list[Note]:
    """去掉写在无声处的音"""
    return poly.drop_bleed(notes, y, sr, rel_db=-45)


def count_impossible(notes: list[Note], y: np.ndarray, sr: int) -> int:
    """有多少音不可能是弹出来的，包括写在无声处的"""
    playable = [n for n, bad in zip(notes, impossible(notes), strict=True) if not bad]
    return len(notes) - len(audible(playable, y, sr))


def _tidy(notes: list[Note], y: np.ndarray, sr: int, fallback: Callable[[np.ndarray, int], list[Note]]) -> list[Note]:
    """去掉无声处的音、同一个音写了两遍的（清音和失真各写一遍）；失控的段换成 fallback 的结果"""
    kept: list[Note] = []
    last: dict[int, float] = {}
    for n in audible(sorted(notes, key=lambda n: (n.onset, n.pitch)), y, sr):
        if n.onset - last.get(n.pitch, -1) >= TOGETHER:
            last[n.pitch] = n.onset
            kept.append(n)
    def segment(n: Note) -> int:
        return int(n.onset // SEGMENT)

    at = np.array([segment(n) for n in kept])
    bad = impossible(kept)
    runaway = {s for s in set(at.tolist()) if bad[at == s].mean() > RUNAWAY}
    if not runaway:
        return kept
    log.warning("MuScriptor 在 %s 秒处失控，这几段改用 basic-pitch", "、".join(f"{s * SEGMENT:.0f}" for s in sorted(runaway)))
    kept = [n for n in kept if segment(n) not in runaway]
    kept += [n for n in fallback(y, sr) if segment(n) in runaway]
    return sorted(kept, key=lambda n: (n.onset, n.pitch))


@cache
def _muscriptor():
    from muscriptor import TranscriptionModel

    return TranscriptionModel.load_model("medium")


def muscriptor(y: np.ndarray, sr: int) -> list[Note]:
    """MuScriptor（ISMIR 2026，多乐器转写，权重 CC BY-NC 4.0）：限定只输出吉他类乐器，各段独立（见文件开头）。"""
    import torch
    from muscriptor.events import NoteEndEvent

    lo, hi = RANGE
    notes = []
    with redirect_stdout(sys.stderr):  # 它往标准输出打耗时
        for ev in _muscriptor().transcribe((torch.from_numpy(np.ascontiguousarray(y, dtype=np.float32)), sr),
                                           instruments=GUITARS, prelude_forcing=False, batch_size=4):
            if isinstance(ev, NoteEndEvent):
                s = ev.start_event
                if lo <= s.pitch <= hi and ev.end_time > s.start_time:
                    notes.append(Note(s.start_time, ev.end_time, s.pitch))
    return _tidy(notes, y, sr, basic_pitch)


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

