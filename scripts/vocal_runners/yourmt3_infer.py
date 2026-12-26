"""在 YourMT3+ 自己的环境（tools/YourMT3/.venv）里运行：人声 wav → 音符 JSON。

由 bapu.vocal 通过子进程调用，不要用 bapu 的环境运行（它要 transformers 4.39，和 bapu 的依赖分开）。
  python yourmt3_infer.py <jobs.json>
jobs.json：[[输入 wav, 输出 json], ...]
输出 json：每个 SHIFTS 一份 [[onset 秒, offset 秒, MIDI 音高], ...]，只留歌声（YourMT3 把歌声记成 program 65）

模型经 mt3-infer 加载，checkpoint 在 tools/YourMT3/checkpoints（YPTF.MoE+Multi，noPS）。
"""

import json
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2] / "tools/YourMT3"
os.environ.setdefault("MT3_CHECKPOINT_DIR", str(ROOT / "checkpoints"))

import librosa  # noqa: E402
import mido  # noqa: E402
import numpy as np  # noqa: E402
from mt3_infer import load_model  # noqa: E402

SR = 16000
SINGING = 65
# 开头垫这么多秒静音各跑一遍。模型按固定长度切段，同一句歌词落在段里的位置不同，结果会差很多：
# 有时整句漏掉，有时记成小号、鼓。几遍的结果由 bapu.vocal.vote 投票合并
SHIFTS = (0.0, 0.5, 1.0, 1.5)


def singing_notes(mid: mido.MidiFile) -> list[list[float]]:
    out, active = [], {}
    for track in mid.tracks:
        tick, tempo, program = 0, 500000, {}
        for msg in track:
            tick += msg.time
            t = mido.tick2second(tick, mid.ticks_per_beat, tempo)
            if msg.type == "set_tempo":
                tempo = msg.tempo
            elif msg.type == "program_change":
                program[msg.channel] = msg.program
            elif msg.type == "note_on" and msg.velocity > 0:
                active[(msg.channel, msg.note)] = (t, program.get(msg.channel, 0))
            elif msg.type in ("note_on", "note_off") and (msg.channel, msg.note) in active:
                start, prog = active.pop((msg.channel, msg.note))
                if prog == SINGING and msg.channel != 9 and t > start:
                    out.append([start, t, float(msg.note)])
    return sorted(out)


def main() -> None:
    jobs = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
    model = load_model("yourmt3", device="cuda")
    for src, dst in jobs:
        y, _ = librosa.load(src, sr=SR, mono=True)
        passes = []
        for shift in SHIFTS:
            padded = np.concatenate([np.zeros(int(shift * SR)), y]).astype(np.float32)
            notes = singing_notes(model.transcribe(padded, sr=SR))
            passes.append([[max(0.0, a - shift), b - shift, p] for a, b, p in notes if b > shift])
        pathlib.Path(dst).write_text(json.dumps(passes), encoding="utf-8")


if __name__ == "__main__":
    main()
