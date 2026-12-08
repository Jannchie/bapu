"""在 ROSVOT 自己的环境（tools/ROSVOT/.venv）里运行：人声 wav → 音符 JSON。

由 bapu.vocal 通过子进程调用，不要用 bapu 的环境运行。
  python rosvot_infer.py <jobs.json>
jobs.json：[[输入 wav, 输出 json], ...]
输出 json：[[onset 秒, offset 秒, MIDI 音高（浮点）], ...]

ROSVOT 每段最多 max_frames=4000 帧（24kHz、hop 128，约 21 秒），所以先在静音处把整首切成 ≤18 秒的段，
连同起点写进清单，调用官方 inference/rosvot.py 批量推理，再按起点把各段的 MIDI 拼回整首。
"""

import json
import os
import pathlib
import subprocess
import sys
import tempfile

import librosa
import numpy as np
import pretty_midi
import soundfile as sf

ROOT = pathlib.Path(__file__).resolve().parents[2] / "tools/ROSVOT"
SR = 24000
MAX_SEG = 18.0
MIN_SEG = 0.5


def split_points(y: np.ndarray) -> list[tuple[int, int]]:
    """切成 ≤ MAX_SEG 秒的段：先按静音分，过长的段在能量最低处继续切。"""
    hop = 256
    rms = librosa.feature.rms(y=y, frame_length=1024, hop_length=hop)[0]
    segs = [(int(a), int(b)) for a, b in librosa.effects.split(y, top_db=40, frame_length=1024, hop_length=hop)]
    out: list[tuple[int, int]] = []
    limit = int(MAX_SEG * SR)
    while segs:
        a, b = segs.pop(0)
        if b - a <= limit:
            if b - a >= MIN_SEG * SR:
                out.append((a, b))
            continue
        # 在 [a + limit/2, a + limit] 里找能量最低的位置切开
        lo, hi = (a + limit // 2) // hop, (a + limit) // hop
        cut = (lo + int(np.argmin(rms[lo:hi]))) * hop
        segs[0:0] = [(a, cut), (cut, b)]
    return out


def transcribe(wav: str, work: pathlib.Path) -> list[list[float]]:
    y, _ = librosa.load(wav, sr=SR, mono=True)
    segs = split_points(y)
    items, starts = [], {}
    for i, (a, b) in enumerate(segs):
        name = f"seg{i:04d}"
        path = work / "wav" / f"{name}.wav"
        path.parent.mkdir(parents=True, exist_ok=True)
        sf.write(path, y[a:b], SR)
        items.append({"item_name": name, "wav_fn": str(path)})
        starts[name] = a / SR
    meta = work / "metadata.json"
    meta.write_text(json.dumps(items), encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    subprocess.run([sys.executable, "inference/rosvot.py", "-o", str(work / "out"), "--metadata", str(meta),
                    "--ds_workers", "0", "--no_save_every_npy"],
                   cwd=ROOT, env=env, check=True, stdout=subprocess.DEVNULL)
    notes = []
    for name, t0 in starts.items():
        mid = work / "out" / "midi" / f"{name}.mid"
        if not mid.exists():
            continue
        for n in pretty_midi.PrettyMIDI(str(mid)).instruments[0].notes:
            notes.append([t0 + n.start, t0 + n.end, float(n.pitch)])
    return sorted(notes)


def main() -> None:
    jobs = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf8"))
    for wav, out in jobs:
        with tempfile.TemporaryDirectory() as d:
            notes = transcribe(wav, pathlib.Path(d))
        pathlib.Path(out).write_text(json.dumps(notes), encoding="utf8")
        print(f"done {wav}: {len(notes)} notes", flush=True)


if __name__ == "__main__":
    main()
