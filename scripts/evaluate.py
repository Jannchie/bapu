"""端到端评测：在 data/testset 的混音上跑完整流程，与 POP909 标注对比。

指标：
  beat / downbeat   mir_eval F 值（±70ms）
  key               MIREX 加权分（关系大小调 0.3、属调 0.5）
  chord root/majmin 按时长加权的和弦准确率
  melody            旋律音符 F 值（起音 ±50ms，不看结束）。合成曲的旋律是乐器演奏，
                    分离时会进 other 而不是 vocals，所以这里用 melody.wav 单独测旋律转写

用法：uv run python scripts/evaluate.py [--ids 042 266] [--redo]
"""

import argparse
import json
import sys
from pathlib import Path

import mir_eval
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from bapu import audio, pipeline, poly  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
TESTSET = ROOT / "data/testset"
OUT = ROOT / "out/eval"


def chord_scores(ref, est) -> tuple[float, float]:
    ri = np.array([[a, b] for a, b, _ in ref])
    rl = [lab for *_, lab in ref]
    ei = np.array([[c["start"], c["end"]] for c in est])
    el = [c["label"] for c in est]
    ei, el = mir_eval.util.adjust_intervals(ei, el, ri.min(), ri.max(), "N", "N")
    ints, r, e = mir_eval.util.merge_labeled_intervals(ri, rl, ei, el)
    dur = mir_eval.util.intervals_to_durations(ints)
    return (mir_eval.chord.weighted_accuracy(mir_eval.chord.root(r, e), dur),
            mir_eval.chord.weighted_accuracy(mir_eval.chord.majmin(r, e), dur))


def melody_f(gt) -> float:
    y, sr = audio.load(TESTSET / gt["id"] / "melody.wav", sr=22050, mono=True)
    notes = poly.monophonize(poly.to_notes(poly.infer(y[0], sr)))
    ref = np.array(gt["melody"])
    est = np.array([[n.onset, n.offset, n.pitch] for n in notes])
    hz = lambda p: 440 * 2 ** ((p - 69) / 12)  # noqa: E731
    return mir_eval.transcription.precision_recall_f1_overlap(
        ref[:, :2], hz(ref[:, 2]), est[:, :2], hz(est[:, 2]), offset_ratio=None)[2]


def evaluate(song: Path, redo: bool) -> dict:
    gt = json.loads((song / "gt.json").read_text())
    out = OUT / song.name
    if redo and (out / "raw.json").exists():
        (out / "raw.json").unlink()
    a = pipeline.run(song / "mix.wav", out, pipeline.Options(title=song.name))
    beats = np.array(a["grid"]["beats"])
    downs = beats[a["grid"]["bar_starts"]]
    end = gt["beats"][-1] + 0.1
    beats, downs = beats[(beats > 0) & (beats < end)], downs[(downs > 0) & (downs < end)]
    ref_key = gt["key"].replace(":maj", " major").replace(":min", " minor")
    est_key = f"{['C','Db','D','Eb','E','F','Gb','G','Ab','A','Bb','B'][a['key']['tonic']]} {a['key']['mode']}"
    root, majmin = chord_scores(gt["chords"], a["chords"])
    return {
        "id": song.name,
        "tempo": f"{a['tempo']:.0f}/{gt['tempo']:.0f}",
        "beat": mir_eval.beat.f_measure(np.array(gt["beats"]), beats),
        "downbeat": mir_eval.beat.f_measure(np.array(gt["downbeats"]), downs),
        "key": mir_eval.key.weighted_score(ref_key, est_key),
        "key_str": f"{gt['key']}→{a['key']['name']}",
        "root": root,
        "majmin": majmin,
        "melody": melody_f(gt),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ids", nargs="*")
    parser.add_argument("--redo", action="store_true", help="重新跑模型（默认复用 raw.json）")
    args = parser.parse_args()
    songs = sorted(p for p in TESTSET.iterdir() if p.is_dir() and (not args.ids or p.name in args.ids))
    rows = []
    metrics = ["beat", "downbeat", "key", "root", "majmin", "melody"]
    print(f"{'id':>4} {'tempo':>8} " + " ".join(f"{m:>8}" for m in metrics) + "  key")
    for song in songs:
        r = evaluate(song, args.redo)
        rows.append(r)
        print(f"{r['id']:>4} {r['tempo']:>8} " + " ".join(f"{r[m]:8.3f}" for m in metrics) + f"  {r['key_str']}", flush=True)
    print(f"{'mean':>4} {'':>8} " + " ".join(f"{np.mean([r[m] for r in rows]):8.3f}" for m in metrics))


if __name__ == "__main__":
    main()
