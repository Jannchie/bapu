"""吉他评测（GuitarSet）：转写准确度 + 指法（选弦）与真人的一致率。

GuitarSet：6 位吉他手 × 60 段木吉他录音，六路拾音器录制，所以每个音都有弦号标注。
惯例用 05 号吉他手（60 段）做测试集。数据放在 data/GuitarSet/{annotation,audio_mono-mic}/。

两项：
  转写  bapu.guitar.METHODS 的音符 F 值（mir_eval，起音 ±50ms，音高 ±50 音分）：COnP、COnPOff
  指法  把标注里的真实音符交给 bapu.tab 的指法算法，按音统计「弦和品都与真人相同」的比例，
        不受转写误差干扰；对照组是「每个音都取最低品位」

用法：
  uv run python scripts/eval_guitar.py                       # 05 号吉他手全部，两项都测
  uv run python scripts/eval_guitar.py --methods basic_pitch muscriptor --limit 20
  uv run python scripts/eval_guitar.py --only tab --player 00 01 02 03 04 05
"""

import argparse
import json
import sys
from pathlib import Path

import mir_eval
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from bapu import audio, guitar, tab  # noqa: E402
from bapu.notes import Note  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/GuitarSet"
OUT = ROOT / "out/guitarset"


def load_gt(jams_path: Path) -> list[tuple[float, float, int, int]]:
    """[(onset, offset, MIDI 音高, 弦号 1–6，1 为最细的高音 E 弦)]。

    JAMS 里每根弦一个 note_midi 标注，data_source 0 是最粗的低音 E 弦。
    """
    jam = json.loads(jams_path.read_text(encoding="utf-8"))
    out = []
    for ann in jam["annotations"]:
        if ann["namespace"] != "note_midi":
            continue
        string = 6 - int(ann["annotation_metadata"]["data_source"])
        for o in ann["data"]:
            out.append((o["time"], o["time"] + o["duration"], int(round(o["value"])), string))
    return sorted(out)


def note_scores(gt, est: list[Note]) -> dict[str, float]:
    if not est:
        return {"COnPOff": 0.0, "COnP": 0.0}
    hz = lambda p: 440 * 2 ** ((np.asarray(p, dtype=float) - 69) / 12)  # noqa: E731
    ri, rp = np.array([[a, b] for a, b, *_ in gt]), hz([p for _, _, p, _ in gt])
    ei, ep = np.array([[n.onset, n.offset] for n in est]), hz([n.pitch for n in est])
    tr = mir_eval.transcription
    return {
        "COnPOff": tr.precision_recall_f1_overlap(ri, rp, ei, ep, onset_tolerance=0.05, pitch_tolerance=50,
                                                  offset_ratio=0.2, offset_min_tolerance=0.05)[2],
        "COnP": tr.precision_recall_f1_overlap(ri, rp, ei, ep, onset_tolerance=0.05, pitch_tolerance=50,
                                               offset_ratio=None)[2],  # type: ignore[arg-type]
    }


def transcribe(name: str, method: str, redo: bool) -> list[Note]:
    cache = OUT / name / f"{method}.json"
    if cache.exists() and not redo:
        return [Note(**n) for n in json.loads(cache.read_text(encoding="utf-8"))]
    y, sr = audio.load(DATA / "audio_mono-mic" / f"{name}_mic.wav", sr=44100, mono=True)
    notes = guitar.transcribe(y[0], sr, method)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps([n.to_dict() for n in notes]), encoding="utf-8")
    return notes


def tab_scores(gt) -> dict[str, float]:
    """真实音符 → 指法算法，与标注的弦/品逐音比较。时间换成 tick 时按 120 BPM（一拍 0.5 秒）。"""
    ticks = lambda t: int(round(t / 0.5 * tab.TPB))  # noqa: E731
    groups: dict[int, list[int]] = {}
    for i, (a, *_rest) in enumerate(gt):
        groups.setdefault(int(round(a / 0.03)), []).append(i)  # 30ms 内同时起音算一个和弦
    keys = sorted(groups)
    events, members = [], []
    for k, key in enumerate(keys):
        idx = groups[key]
        start = ticks(min(gt[i][0] for i in idx))
        end = max(ticks(max(gt[i][1] for i in idx)), start + 1)
        if k + 1 < len(keys):
            end = min(end, max(start + 1, ticks(min(gt[i][0] for i in groups[keys[k + 1]]))))
        events.append(tab.TabEvent(start, end, tuple(sorted({gt[i][2] for i in idx}))))
        members.append(idx)
    kept = list(events)
    tab.assign_fingering(events, tab.GUITAR)
    alive = {id(e) for e in events}
    hit = naive_hit = total = 0
    for ev, idx in zip(kept, members):
        for i in idx:
            _, _, pitch, string = gt[i]
            total += 1
            fret = pitch - tab.GUITAR[string - 1]
            naive = min(((s, pitch - o) for s, o in enumerate(tab.GUITAR, 1) if 0 <= pitch - o <= tab.MAX_FRET),
                        key=lambda x: x[1], default=None)
            naive_hit += naive == (string, fret)
            if id(ev) in alive:
                hit += any(s == string and f == fret for s, f in ev.fingering
                           if tab.GUITAR[s - 1] + f == pitch)
    return {"tab": hit / max(total, 1), "tab_naive": naive_hit / max(total, 1)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--methods", nargs="*", default=list(guitar.METHODS), choices=list(guitar.METHODS))
    parser.add_argument("--player", nargs="*", default=["05"])
    parser.add_argument("--only", choices=["notes", "tab"])
    parser.add_argument("--limit", type=int)
    parser.add_argument("--redo", action="store_true")
    args = parser.parse_args()

    names = sorted(p.stem for p in (DATA / "annotation").glob("*.jams") if p.stem[:2] in args.player)
    if args.limit:
        names = names[: args.limit]
    if not names:
        sys.exit("没有数据：把 GuitarSet 的 annotation.zip 和 audio_mono-mic.zip 解压到 data/GuitarSet/")

    cols = ([] if args.only == "tab" else [f"{m}:{k}" for m in args.methods for k in ("COnP", "COnPOff")]) \
        + ([] if args.only == "notes" else ["tab", "tab_naive"])
    print(f"{len(names)} 段  " + "  ".join(cols))
    rows = []
    for name in names:
        gt = load_gt(DATA / "annotation" / f"{name}.jams")
        row: dict[str, float] = {}
        if args.only != "tab":
            for m in args.methods:
                row.update({f"{m}:{k}": v for k, v in note_scores(gt, transcribe(name, m, args.redo)).items()})
        if args.only != "notes":
            row.update(tab_scores(gt))
        rows.append(row)
        print(f"{name:<28}" + " ".join(f"{row[c]:8.3f}" for c in cols), flush=True)
    mean = {c: float(np.mean([r[c] for r in rows])) for c in cols}
    print(f"{'mean':<28}" + " ".join(f"{mean[c]:8.3f}" for c in cols))
    # comp（伴奏）与 solo（独奏）分开看
    for kind in ("comp", "solo"):
        sub = [r for n, r in zip(names, rows) if n.endswith(kind)]
        if sub:
            print(f"{'  ' + kind:<28}" + " ".join(f"{np.mean([r[c] for r in sub]):8.3f}" for c in cols))
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "results.json").write_text(json.dumps({"names": names, "rows": rows, "mean": mean}, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
