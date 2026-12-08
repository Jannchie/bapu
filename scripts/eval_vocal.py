"""主唱转写评测：在 MIR-ST500 真实歌曲上，比较 bapu.vocal.METHODS 里各方法的音符 F 值。

先运行 scripts/download_mirst500.py 下载音频。流程：
  混音 → separate（RoFormer 6 轨 + karaoke）→ 主唱轨 → 转写方法 → 与标注对比
分轨与转写结果缓存在 out/mirst500/<id>/，换方法只重跑转写。

指标（MIR-ST500 论文的标准，mir_eval，起音容差 ±50ms，音高容差 ±50 音分）：
  COnPOff  起音、音高、结束都对（结束容差为时长的 20%，至少 50ms）
  COnP     起音、音高对
  COn      只看起音

起音的整体偏移在 ±50ms 容差下影响很大。「校准后」一列做 2 折交叉：在一半歌上找让 COn 最高的整体平移量，
用到另一半上。只作参考：最佳平移量逐首在各方法间高度相关（相关系数约 0.8），
说明其中有 YouTube 音频与标注本身的错位，不全是模型延迟，所以正式流程不做平移。

用法：
  uv run python scripts/eval_vocal.py                          # 全部已下载的歌，默认方法
  uv run python scripts/eval_vocal.py --methods some some_detail --stem vocals
  uv run python scripts/eval_vocal.py --ids 401 403 --redo
"""

import argparse
import json
import sys
from pathlib import Path

import mir_eval
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from bapu import audio, separate, vocal  # noqa: E402
from bapu.notes import Note  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/MIR-ST500"
OUT = ROOT / "out/mirst500"
STEMS = ("lead", "vocals")  # lead：karaoke 拆出的主唱；vocals：全部人声（对照 karaoke 是否有帮助）
METRICS = ("COnPOff", "COnP", "COn")


def stem_audio(song_id: str, stem: str) -> tuple[np.ndarray, int]:
    """主唱 / 人声分轨（单声道 44.1kHz），没有缓存时跑一次分离并把两轨都存下。"""
    d = OUT / song_id
    path = d / f"{stem}.wav"
    if not path.exists():
        y, sr = audio.load(DATA / "audio" / f"{song_id}.opus", sr=separate.SR)
        stems = separate.separate(y, sr)
        for s in STEMS:
            audio.save(d / f"{s}.wav", audio.to_mono(stems[s]), sr)
    y, sr = audio.load(path, sr=separate.SR, mono=True)
    return y[0], sr


def transcribe(song_id: str, stem: str, method: str, redo: bool) -> list[Note]:
    cache = OUT / song_id / f"{method}_{stem}.json"
    if cache.exists() and not redo:
        return [Note(**n) for n in json.loads(cache.read_text(encoding="utf-8"))]
    y, sr = stem_audio(song_id, stem)
    notes, _ = vocal.transcribe(y, sr, method)
    cache.write_text(json.dumps([n.to_dict() for n in notes]), encoding="utf-8")
    return notes


def scores(ref: list[list[float]], est: list[Note]) -> dict[str, float]:
    hz = lambda p: 440 * 2 ** ((np.asarray(p, dtype=float) - 69) / 12)  # noqa: E731
    r = np.array(ref)
    ri, rp = r[:, :2], hz(r[:, 2])
    if not est:
        return dict.fromkeys(METRICS, 0.0)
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


LAGS = np.arange(-0.12, 0.1201, 0.005)


def shift(notes: list[Note], lag: float) -> list[Note]:
    return [Note(n.onset + lag, n.offset + lag, n.pitch, n.velocity) for n in notes if n.onset + lag >= 0]


def best_lag(pairs: list[tuple[list, list[Note]]]) -> float:
    """在这些歌上让平均 COn 最高的整体平移量（秒）。"""
    def con(lag: float) -> float:
        return float(np.mean([scores(ref, shift(est, lag))["COn"] for ref, est in pairs]))
    return float(max(LAGS, key=con))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--methods", nargs="*", default=[vocal.DEFAULT], choices=list(vocal.METHODS))
    parser.add_argument("--stem", default="lead", choices=STEMS)
    parser.add_argument("--ids", nargs="*")
    parser.add_argument("--redo", action="store_true", help="重新转写（分轨缓存保留）")
    args = parser.parse_args()

    gt: dict[str, list] = json.loads((DATA / "MIR-ST500_corrected.json").read_text(encoding="utf-8"))
    ids = sorted((p.stem for p in (DATA / "audio").glob("*.opus")), key=int)
    if args.ids:
        ids = [i for i in ids if i in args.ids]
    if not ids:
        sys.exit("没有音频：先运行 scripts/download_mirst500.py")

    cols = [f"{m}:{k}" for m in args.methods for k in METRICS]
    print(f"stem={args.stem}  {len(ids)} 首")
    print(f"{'id':>4} " + " ".join(f"{c:>22}" for c in cols))
    rows: dict[str, dict[str, float]] = {}
    ests: dict[str, dict[str, list[Note]]] = {m: {} for m in args.methods}
    for song_id in ids:
        row = {}
        for m in args.methods:
            ests[m][song_id] = est = transcribe(song_id, args.stem, m, args.redo)
            s = scores(gt[song_id], est)
            row.update({f"{m}:{k}": v for k, v in s.items()})
        rows[song_id] = row
        print(f"{song_id:>4} " + " ".join(f"{row[c]:22.3f}" for c in cols), flush=True)
    mean = {c: float(np.mean([r[c] for r in rows.values()])) for c in cols}
    print(f"{'mean':>4} " + " ".join(f"{mean[c]:22.3f}" for c in cols))

    # 2 折交叉校准起音偏移
    calibrated: dict[str, dict] = {}
    if len(ids) >= 4:
        folds = [ids[0::2], ids[1::2]]
        print("\n起音偏移校准后（2 折交叉）：")
        for m in args.methods:
            per_song, lags = {}, []
            for k in range(2):
                train, test = folds[k], folds[1 - k]
                lag = best_lag([(gt[i], ests[m][i]) for i in train])
                lags.append(lag)
                for i in test:
                    per_song[i] = scores(gt[i], shift(ests[m][i], lag))
            cm = {k: float(np.mean([v[k] for v in per_song.values()])) for k in METRICS}
            calibrated[m] = {"lags": lags, "mean": cm}
            print(f"  {m:>12}  平移 {lags[0] * 1000:+.0f} / {lags[1] * 1000:+.0f} ms  "
                  + "  ".join(f"{k} {cm[k]:.3f}" for k in METRICS))
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"results_{args.stem}.json").write_text(
        json.dumps({"songs": rows, "mean": mean, "calibrated": calibrated}, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
