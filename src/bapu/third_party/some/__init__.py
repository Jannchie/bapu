"""SOME（Singing-Oriented MIDI Extractor，openvpi，MIT 许可，见 LICENSE）推理部分的精简移植。

原仓库：https://github.com/openvpi/SOME （移植自 commit e523eef）
只保留推理用到的模型结构（model / conform / attention / conv）、mel 特征（spec）、
解码（infer_utils）和静音切片（slicer2），去掉了训练、lightning 等依赖。
权重：v1.0.0-baseline 发布的 0119_continuous256_5spk，首次使用时下载到 ~/.cache/bapu/some/。
"""

import io
import urllib.request
import zipfile
from functools import cache
from pathlib import Path

import numpy as np
import torch
import yaml

from .infer_utils import decode_bounds_to_alignment, decode_gaussian_blurred_probs, decode_note_sequence
from .model import midi_conforms
from .slicer2 import Slicer
from .spec import MelSpectrogram

WEIGHTS_URL = "https://github.com/openvpi/SOME/releases/download/v1.0.0-baseline/0119_continuous128_5spk.zip"
CACHE = Path.home() / ".cache" / "bapu" / "some"
MODEL_DIR = "0119_continuous256_5spk"  # 压缩包里的目录名与文件名不一致，以目录名为准
CKPT = "model_ckpt_steps_100000_simplified.ckpt"


def _ensure_weights() -> Path:
    d = CACHE / MODEL_DIR
    if not (d / CKPT).exists():
        print(f"下载 SOME 权重（约 435MB）：{WEIGHTS_URL}", flush=True)
        data = urllib.request.urlopen(WEIGHTS_URL).read()
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for name in z.namelist():
                if name.endswith((CKPT, "config.yaml")):
                    target = CACHE / MODEL_DIR / Path(name).name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(z.read(name))
    return d


class Some:
    def __init__(self, device: str):
        d = _ensure_weights()
        self.config = yaml.safe_load((d / "config.yaml").read_text(encoding="utf-8"))
        c = self.config
        self.device = device
        self.sr = c["audio_sample_rate"]
        self.timestep = c["hop_size"] / self.sr
        self.mel = MelSpectrogram(
            n_mel_channels=c["units_dim"], sampling_rate=self.sr, win_length=c["win_size"],
            hop_length=c["hop_size"], mel_fmin=c["fmin"], mel_fmax=c["fmax"],
        ).to(device)
        model = midi_conforms(c)
        state = torch.load(d / CKPT, map_location=device)["state_dict"]
        model.load_state_dict({k[len("model."):]: v for k, v in state.items() if k.startswith("model.")}, strict=True)
        self.model = model.eval().to(device)

    @torch.no_grad()
    def _segment(self, wav: np.ndarray) -> dict[str, np.ndarray]:
        c = self.config
        units = self.mel(torch.from_numpy(wav).float()[None].to(self.device)).transpose(1, 2)
        pitch = torch.zeros(units.shape[:2], dtype=torch.float32, device=self.device)
        masks = torch.ones_like(pitch, dtype=torch.bool)
        probs, bounds = self.model(x=units, f0=pitch, mask=masks, sig=True)
        probs = probs * masks[..., None]
        bounds = bounds * masks
        unit2note = decode_bounds_to_alignment(bounds) * masks
        midi, rest = decode_gaussian_blurred_probs(
            probs, vmin=c["midi_min"], vmax=c["midi_max"], deviation=c["midi_prob_deviation"],
            threshold=c["rest_threshold"],
        )
        note_midi, note_dur, note_mask = decode_note_sequence(unit2note, midi, ~rest & masks)
        return {
            "note_midi": note_midi.squeeze(0).cpu().numpy(),
            "note_dur": note_dur.squeeze(0).cpu().numpy() * self.timestep,
            "note_rest": (~note_mask).squeeze(0).cpu().numpy(),
        }

    def transcribe(self, y: np.ndarray) -> list[tuple[float, float, float]]:
        """y：单声道，采样率 self.sr。返回 [(onset 秒, offset 秒, 浮点 MIDI 音高), ...]。"""
        chunks = Slicer(sr=self.sr, max_sil_kept=1000).slice(y.astype(np.float32))
        offsets = [ch["offset"] for ch in chunks]
        notes = []
        for i, ch in enumerate(chunks):
            seg = self._segment(ch["waveform"])
            ends = offsets[i] + np.cumsum(seg["note_dur"])
            starts = np.concatenate([[offsets[i]], ends[:-1]])
            limit = offsets[i + 1] if i + 1 < len(offsets) else np.inf
            for a, b, p, r in zip(starts, ends, seg["note_midi"], seg["note_rest"]):
                b = min(b, limit)
                if a < b and not r:
                    notes.append((float(a), float(b), float(p)))
        return notes


@cache
def load(device: str) -> Some:
    return Some(device)
