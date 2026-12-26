"""评测共用的音符指标（MIR-ST500 论文的标准）。不 import torch：eval_lyrics.py 的多进程里用不起。"""

import mir_eval
import numpy as np

METRICS = ("COnPOff", "COnP", "COn")


def hz(pitch) -> np.ndarray:
    return 440 * 2 ** ((np.asarray(pitch, dtype=float) - 69) / 12)


def scores(ref: list[list[float]], est: list) -> dict[str, float]:
    """标注 [[起, 止, 音高], ...] 和转写的音符（bapu.notes.Note）比，各指标的 F1。"""
    if not est:
        return dict.fromkeys(METRICS, 0.0)
    r = np.array(ref)
    ri, rp = r[:, :2], hz(r[:, 2])
    ei = np.array([[n.onset, n.offset] for n in est])
    ep = hz([n.pitch for n in est])
    tr = mir_eval.transcription
    return {
        "COnPOff": tr.precision_recall_f1_overlap(ri, rp, ei, ep, onset_tolerance=0.05, pitch_tolerance=50,
                                                  offset_ratio=0.2, offset_min_tolerance=0.05)[2],
        "COnP": tr.precision_recall_f1_overlap(ri, rp, ei, ep, onset_tolerance=0.05, pitch_tolerance=50,
                                               offset_ratio=None)[2],  # type: ignore[arg-type]
        "COn": tr.onset_precision_recall_f1(ri, ei, onset_tolerance=0.05)[2],
    }
