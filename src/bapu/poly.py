"""basic-pitch（ONNX）转写：多音伴奏直接用，单音声部再做单音化。"""

from dataclasses import dataclass
from functools import cache
from pathlib import Path

import basic_pitch
import librosa
import numpy as np
import onnxruntime as ort
from basic_pitch.constants import AUDIO_N_SAMPLES, AUDIO_SAMPLE_RATE, FFT_HOP
from basic_pitch.inference import unwrap_output, window_audio_file
from basic_pitch.note_creation import model_frames_to_time, output_to_notes_polyphonic

from .notes import Note

MODEL_PATH = Path(basic_pitch.__file__).parent / "saved_models/icassp_2022/nmp.onnx"
N_OVERLAP_FRAMES = 30
LOWEST = 21  # Posteriors 第 0 列的音高


@dataclass
class Posteriors:
    note: np.ndarray  # (frames, 88)
    onset: np.ndarray
    contour: np.ndarray  # (frames, 264)，每半音 3 格
    times: np.ndarray  # 每帧时间（秒）


@cache
def _session() -> ort.InferenceSession:
    providers = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider") if p in ort.get_available_providers()]
    try:
        return ort.InferenceSession(str(MODEL_PATH), providers=providers)
    except Exception:
        return ort.InferenceSession(str(MODEL_PATH), providers=["CPUExecutionProvider"])


def infer(y: np.ndarray, sr: int, batch: int = 32) -> Posteriors:
    """y 为单声道。"""
    audio = librosa.resample(y, orig_sr=sr, target_sr=AUDIO_SAMPLE_RATE) if sr != AUDIO_SAMPLE_RATE else y
    audio = audio.astype(np.float32)
    overlap_len = N_OVERLAP_FRAMES * FFT_HOP
    hop = AUDIO_N_SAMPLES - overlap_len
    original_len = len(audio)
    padded = np.concatenate([np.zeros(overlap_len // 2, dtype=np.float32), audio])
    windows = np.stack([w for w, _ in window_audio_file(padded, hop)])  # (n, samples, 1)
    names = ["StatefulPartitionedCall:1", "StatefulPartitionedCall:2", "StatefulPartitionedCall:0"]
    outs: dict[str, list[np.ndarray]] = {"note": [], "onset": [], "contour": []}
    session = _session()
    for i in range(0, len(windows), batch):
        result = session.run(names, {"serving_default_input_2:0": windows[i : i + batch]})
        for key, value in zip(("note", "onset", "contour"), result):
            outs[key].append(value)
    post = {k: unwrap_output(np.concatenate(v), original_len, N_OVERLAP_FRAMES) for k, v in outs.items()}
    return Posteriors(post["note"], post["onset"], post["contour"], model_frames_to_time(len(post["note"])))


def to_notes(
    post: Posteriors,
    onset_thresh: float = 0.5,
    frame_thresh: float = 0.3,
    min_note_ms: float = 80,
    min_pitch: int = 21,
    max_pitch: int = 108,
) -> list[Note]:
    min_len = int(round(min_note_ms / 1000 * AUDIO_SAMPLE_RATE / FFT_HOP))
    events = output_to_notes_polyphonic(
        post.note, post.onset, onset_thresh=onset_thresh, frame_thresh=frame_thresh, min_note_len=min_len,
        infer_onsets=True, max_freq=librosa.midi_to_hz(max_pitch + 0.5), min_freq=librosa.midi_to_hz(min_pitch - 0.5),
        melodia_trick=True,
    )
    times = post.times
    notes = [
        Note(float(times[s]), float(times[min(e, len(times) - 1)]), int(p), int(np.clip(round(a * 127), 1, 127)))
        for s, e, p, a in events
    ]
    return sorted(notes, key=lambda n: (n.onset, n.pitch))


def monophonize(notes: list[Note], post: Posteriors | None = None) -> list[Note]:
    """同一时刻只保留一条旋律线。

    重叠的音按“响度 × 时长”选主音；与主音八度/五度关系且被完全覆盖的泛音直接丢掉；
    其余重叠部分截断前一个音的尾巴。
    """
    if not notes:
        return []

    def salience(n: Note) -> float:
        return n.velocity * min(n.duration, 1.0)

    kept: list[Note] = []
    for note in sorted(notes, key=lambda n: -salience(n)):
        conflict = False
        for k in kept:
            overlap = min(k.offset, note.offset) - max(k.onset, note.onset)
            if overlap > 0.5 * min(note.duration, k.duration) or (overlap > 0.03 and abs(note.onset - k.onset) < 0.05):
                conflict = True
                break
        if not conflict:
            kept.append(note)
    kept.sort(key=lambda n: n.onset)
    for a, b in zip(kept, kept[1:]):
        if a.offset > b.onset:
            a.offset = b.onset
    return [n for n in kept if n.duration > 0.04]


def drop_bleed(notes: list[Note], y: np.ndarray, sr: int, rel_db: float = -30.0) -> list[Note]:
    """去掉分离残留：所在位置的声部音量比全曲峰值低 rel_db 以上的音。录音结束之后的也去掉。"""
    if not notes:
        return notes
    hop = 512
    rms = np.sqrt(np.convolve(y**2, np.ones(hop) / hop, mode="same")[::hop] + 1e-12)
    peak = np.percentile(rms, 99)
    keep = []
    for n in notes:
        a, b = int(n.onset * sr / hop), max(int(n.offset * sr / hop), int(n.onset * sr / hop) + 1)
        if a < len(rms) and 20 * np.log10(rms[a:b].max() / peak + 1e-12) > rel_db:
            keep.append(n)
    return keep
