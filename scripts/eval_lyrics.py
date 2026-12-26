"""实验：已知歌词时，用字边界修正主唱音符有没有用。数据是 GTSinger 的日文、中文（scripts/download_gtsinger.py）。

比较三种字边界来源（都用 bapu.lyrics.fix_notes 修正同一份转写结果）：
  base     不用歌词：bapu 现有的 SOME（refine 默认后处理）/ YourMT3+ 输出
  oracle   标注的真实字起止（上限）
  aligned  MMS_FA 强制对齐（bapu.lyrics.align）拿标注的歌词文本对齐出来的字起止

两种音频条件：
  clean  GTSinger 清唱原样
  mix    清唱混进 MIR-ST500 的伴奏（原曲减去人声分轨，随机取一首、一段，人声和伴奏 RMS 相同）
         再走 bapu 的分离（separate.separate → lead 轨）：近似“混音分离后的主唱”。伴奏和人声不同调、
         没有和声，比真歌简单，只能说明分离失真下还剩多少作用。

指标和 scripts/eval_vocal.py 相同（note_metrics.py）：mir_eval 音符级 COnPOff / COnP / COn 的 F1（±50ms、±50 音分），逐句算再平均；
另加帧级（10ms）RPA（标注有声帧里，估计也有声且音高差 50 音分以内的比例）和 VFA（标注无声帧里估计有声的比例）。

参考音符的清理（所有方法用同一份）：去掉休止（音高 0）；同一个字里相邻同音高的音并成一个（标注里一个字
被切成几段同音是对齐留下的，听不出来）；去掉短于 50ms 的音（字边界对不齐留下的碎片）。

修正参数（FixParams）按语种两折交叉验证：在一个语种上网格搜索 COnP 最好的参数，用到另一个语种上报告。
对照组“base+平移”：不用歌词，只把转写结果整体平移（平移量同样在另一语种上选）。GTSinger 的音符起点标在字头
辅音上，模型多在元音起音处，有一段整体延迟；字边界修正会顺带消掉它，所以要和“base+平移”比，差值才是字边界
本身的作用。oracle / aligned 修正的都是没平移的转写结果（bapu 正式流程不做整体平移）。

用法：
  uv run python scripts/eval_lyrics.py prepare --cond clean mix   # 分离、转写、CREPE、对齐，结果缓存在 out/lyrics_eval/
  uv run python scripts/eval_lyrics.py run                         # 出表
  uv run python scripts/eval_lyrics.py align                       # 对齐器的字起点误差
  uv run python scripts/eval_lyrics.py fit                         # 在全部句子上选 bapu 的默认参数
"""

import os

# 每个进程的 BLAS / OpenMP 只开一个线程：多进程时线程数乘上去，内存会被撑爆（OpenBLAS 分配失败）。要在 numpy 之前设
for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

import argparse
import itertools
import json
import random
import subprocess
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, replace
from functools import cache
from pathlib import Path

import mir_eval
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

# 只 import 不带 torch 的模块：交叉验证的每个子进程都会重新 import 这个文件，带上 torch 内存就不够了。
# melody、vocal、separate 在准备阶段和 Clip 里按需 import
from bapu import audio, lyrics  # noqa: E402
from bapu.notes import Note  # noqa: E402
from note_metrics import METRICS as NOTE_METRICS  # noqa: E402
from note_metrics import hz, scores  # noqa: E402

DATA = ROOT / "data/GTSinger"
OUT = ROOT / "out/lyrics_eval"
CONDS = ("clean", "mix")
MODELS = ("some", "yourmt3")
SR = 44100
REST = ("<AP>", "<SP>")
WORKERS = 2  # 网格搜索的进程数。每个进程都要一份全部句子，多了内存不够


def clips() -> list[str]:
    return (DATA / "manifest.txt").read_text(encoding="utf-8").splitlines()


def lang_of(clip: str) -> str:
    return clip.split("/")[0]


def load_words(clip: str) -> list[dict]:
    return json.loads((DATA / f"{clip}.json").read_text(encoding="utf-8"))


def sung_words(words: list[dict]) -> list[dict]:
    return [w for w in words if w["word"].strip() and w["word"] not in REST]


def ref_notes(words: list[dict]) -> list[list[float]]:
    """标注音符 [[起, 止, 音高], ...]，清理见文件头。"""
    out: list[list[float]] = []
    for wi, w in enumerate(words):
        for p, a, b in zip(w["note"], w["note_start"], w["note_end"]):
            if p <= 0 or b <= a:
                continue
            if out and out[-1][3] == wi and out[-1][2] == p and a - out[-1][1] < 0.02:
                out[-1][1] = b
            else:
                out.append([a, b, float(p), wi])
    return [n[:3] for n in out if n[1] - n[0] >= 0.05]


def ref_syllables(words: list[dict]) -> list[lyrics.Syllable]:
    return [lyrics.Syllable(w["word"], 0, w["start_time"], w["end_time"]) for w in sung_words(words)]


# ---------------------------------------------------------------- 准备（缓存）


def _dir(cond: str, i: int) -> Path:
    return OUT / cond / f"{i:04d}"


def _accompaniments() -> list[tuple[Path, Path]]:
    """能减出伴奏的歌：(原曲, eval_vocal.py 缓存的人声分轨)"""
    pairs = [(ROOT / "data/MIR-ST500/audio" / f"{d.name}.opus", d / "vocals.wav")
             for d in sorted((ROOT / "out/mirst500").iterdir())]
    return [(opus, v) for opus, v in pairs if v.exists() and opus.exists()]


@cache
def _accompaniment(opus: Path, vocals: Path) -> np.ndarray:
    """原曲减去人声分轨（单声道 44.1kHz）。用到才解码"""
    mix, _ = audio.load(opus, sr=SR, mono=True)
    voc, _ = audio.load(vocals, sr=SR, mono=True)
    n = min(mix.shape[1], voc.shape[1])
    return mix[0, :n] - voc[0, :n]


def _rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(x**2)) + 1e-9)


def prepare_audio(cond: str, items: list[str]) -> None:
    from bapu import separate

    accs = _accompaniments() if cond == "mix" else []
    rng = random.Random(0)
    for i, clip in enumerate(items):
        d = _dir(cond, i)
        dst = d / "audio.wav"
        # 随机数先抽完，跳过已有的也不改变后面的抽样
        k = rng.randrange(len(accs)) if accs else 0
        u = rng.random()
        if dst.exists():
            continue
        y, _ = audio.load(DATA / f"{clip}.wav", sr=SR, mono=True)
        y = y[0]
        if cond == "mix":
            acc = _accompaniment(*accs[k])
            start = int(u * (len(acc) - len(y) - 1))
            seg = acc[start:start + len(y)]
            mix = y + seg * (_rms(y) / _rms(seg))
            peak = np.abs(mix).max()
            if peak > 0.99:
                mix = mix * (0.99 / peak)
            y = audio.to_mono(separate.separate(mix[None], SR)["lead"])
        audio.save(dst, y, SR)
        print(cond, i, flush=True)


def prepare_features(cond: str, items: list[str]) -> None:
    from bapu import melody, vocal

    for i, clip in enumerate(items):
        d = _dir(cond, i)
        y, sr = audio.load(d / "audio.wav", sr=SR, mono=True)
        y = y[0]
        if not (d / "some_raw.json").exists():
            raw, onset = vocal._some_raw(y, sr)
            np.save(d / "onset.npy", onset)
            (d / "some_raw.json").write_text(json.dumps(raw))
        if not (d / "f0.npz").exists():
            m, c = melody.pitch_track(y, sr)
            np.savez(d / "f0.npz", midi=m, conf=c)
        if not (d / "em.npy").exists():
            np.save(d / "em.npy", lyrics.emission(y, sr))
    # YourMT3+：一个子进程跑完全部
    jobs = [[str(_dir(cond, i) / "audio.wav"), str(_dir(cond, i) / "yourmt3_raw.json")]
            for i in range(len(items)) if not (_dir(cond, i) / "yourmt3_raw.json").exists()]
    if jobs:
        with tempfile.TemporaryDirectory() as t:
            jf = Path(t) / "jobs.json"
            jf.write_text(json.dumps(jobs), encoding="utf-8")
            subprocess.run([str(vocal.tool_python("YourMT3")), str(vocal.RUNNERS / "yourmt3_infer.py"), str(jf)], check=True)
        for _, out in jobs:
            Path(out).write_text(json.dumps(vocal.vote(json.loads(Path(out).read_text()))), encoding="utf-8")


# ---------------------------------------------------------------- 评测


class Clip:
    """一句在一种音频条件下的全部缓存。"""

    def __init__(self, cond: str, i: int, clip: str):
        from bapu import melody, vocal

        d = _dir(cond, i)
        self.lang = lang_of(clip)
        words = load_words(clip)
        self.ref = ref_notes(words)
        self.oracle = ref_syllables(words)
        f = np.load(d / "f0.npz")
        self.f0_raw = (f["midi"], f["conf"])
        onset = np.load(d / "onset.npy")
        some_notes, tuning = vocal.refine(json.loads((d / "some_raw.json").read_text()), onset)
        ym = json.loads((d / "yourmt3_raw.json").read_text())
        self.base = {"some": some_notes, "yourmt3": vocal._round_notes(ym)}
        self.tuning = {"some": tuning, "yourmt3": melody.estimate_tuning(f["midi"], f["conf"] > 0.5)}
        units = [lyrics.Unit(s.text, 0) for s in self.oracle]
        lyrics.romanize(units)
        self.aligned = lyrics.align(np.zeros(1), SR, units, em=np.load(d / "em.npy")) if units else []
        self.duration = max([n[1] for n in self.ref] + [1.0]) + 1.0

    def f0(self, model: str) -> tuple[np.ndarray, np.ndarray]:
        return self.f0_raw[0] - self.tuning[model], self.f0_raw[1]


def frame_scores(ref: list[list[float]], est: list[Note], dur: float) -> dict[str, float]:
    t = np.arange(0, dur, 0.01)

    def render(notes):
        f = np.zeros(len(t))
        for a, b, p in notes:
            f[(t >= a) & (t < b)] = hz(p)
        return f

    rf, ef = render(ref), render([(n.onset, n.offset, n.pitch) for n in est])
    rv, rc, ev, ec = mir_eval.melody.to_cent_voicing(t, rf, t, ef)
    return {"RPA": mir_eval.melody.raw_pitch_accuracy(rv, rc, ev, ec),
            "VFA": mir_eval.melody.voicing_measures(rv, ev)[1]}


METRICS = (*NOTE_METRICS, "RPA", "VFA")


def shifted(notes: list[Note], lag: float) -> list[Note]:
    return [replace(n, onset=max(0.0, n.onset + lag), offset=n.offset + lag) for n in notes if n.offset + lag > 0.01]


def evaluate(cs: list[Clip], model: str, source: str, params: lyrics.FixParams | None,
             frames: bool = True, lag: float = 0.0) -> dict[str, float]:
    """source：base（不用歌词）/ oracle / aligned。转写结果先整体平移 lag 秒再修正。"""
    rows = []
    for c in cs:
        est = shifted(c.base[model], lag) if lag else c.base[model]
        if source != "base":
            syl = c.oracle if source == "oracle" else c.aligned
            est, _ = lyrics.fix_notes(est, syl, c.f0(model), params)
        rows.append(scores(c.ref, est) | (frame_scores(c.ref, est, c.duration) if frames else {}))
    return {k: float(np.mean([r[k] for r in rows])) for k in METRICS if k in rows[0]}


LAGS = np.arange(-0.12, 0.0801, 0.01)
GRID = {  # 字边界不用时的情形（snap=0、不并碎片……）由 ABLATION 单独报告，这里只搜用的时候怎么用
    "lag": [-0.04, -0.02, 0.0],
    "near": [0.1, 0.15, 0.2],
    "snap": [0.5, 1.0],
    "split": [None, 0.1, 0.15, 0.2],
    "merge_frag": [0.2, 0.35],
    "drop": [None, 1.0],
    "repitch": [False, True],
}


_W: list["Clip"] = []  # 进程池里每个进程一份全部句子


def _init(cs: list["Clip"]) -> None:
    _W[:] = cs


def _score(task: tuple) -> float:
    idx, model, source, p = task
    return evaluate([_W[i] for i in idx], model, source, p, frames=False)["COnP"]


def search(pool: ProcessPoolExecutor, idx: list[int], model: str, source: str) -> lyrics.FixParams:
    """在 idx 这些句子上网格搜索 COnP 最好的修正参数。"""
    keys = [k for k in GRID if not (source == "oracle" and k == "lag")]
    cands = [replace(lyrics.FixParams(), **dict(zip(keys, vals))) for vals in itertools.product(*(GRID[k] for k in keys))]
    for p in cands:
        if source == "oracle":
            p.lag = 0.0
    s = list(pool.map(_score, [(idx, model, source, p) for p in cands], chunksize=4))
    return cands[int(np.argmax(s))]


ABLATION = {
    "只切开": dict(snap=0.0, merge_step=-1, drop=None, repitch=False),
    "只挪起点": dict(split=None, merge_step=-1, drop=None, repitch=False),
    "只并碎片": dict(split=None, snap=0.0, drop=None, repitch=False),
    "只扔无字音": dict(split=None, snap=0.0, merge_step=-1, repitch=False),
}


def run(conds: list[str]) -> None:
    items = clips()
    langs = sorted({lang_of(c) for c in items})
    results: dict = {}
    for cond in conds:
        cs = [Clip(cond, i, c) for i, c in enumerate(items) if (_dir(cond, i) / "yourmt3_raw.json").exists()]
        print(f"\n=== {cond}：{len(cs)} 句", flush=True)
        with ProcessPoolExecutor(WORKERS, initializer=_init, initargs=(cs,)) as pool:
            for model in MODELS:
                for lang in langs:
                    test = [c for c in cs if c.lang == lang]
                    train = [c for c in cs if c.lang != lang]
                    train_idx = [i for i, c in enumerate(cs) if c.lang != lang]
                    # 对照：不用歌词，只做整体起音平移（在另一语种上选平移量）
                    lag = float(max(LAGS, key=lambda x: evaluate(train, model, "base", None, False, x)["COnP"]))
                    row: dict = {"base": evaluate(test, model, "base", None),
                                 "base+平移": evaluate(test, model, "base", None, lag=lag)}
                    params: dict = {"base+平移": {"lag": round(lag, 3)}}
                    # 字边界直接修正没平移过的转写结果（bapu 里的实际用法：正式流程不做整体平移）
                    for source in ("oracle", "aligned"):
                        p = search(pool, train_idx, model, source)
                        row[source] = evaluate(test, model, source, p)
                        params[source] = asdict(p)
                        for ab, kw in ABLATION.items():
                            row[f"{source}:{ab}"] = evaluate(test, model, source, replace(p, **kw))
                    results[f"{cond}/{model}/{lang}"] = {"n": len(test), "rows": row, "params": params}
                    print(f"\n[{cond} | {model} | {lang} | {len(test)} 句]  参数在另一语种上选")
                    print(f"{'':>18} " + " ".join(f"{k:>8}" for k in METRICS))
                    for name, r in row.items():
                        print(f"{name:>18} " + " ".join(f"{r[k]:8.3f}" for k in METRICS))
                    for name, p in params.items():
                        print(f"  {name} 参数：{p}")
                    OUT.mkdir(parents=True, exist_ok=True)
                    (OUT / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")


def fit(conds: list[str]) -> None:
    """bapu 用的默认参数（lyrics.FixParams）：在这些条件的全部句子上搜，YourMT3+（正式流程）和 SOME（退回时）分开看。"""
    items = clips()
    cs = [Clip(cond, i, c) for cond in conds for i, c in enumerate(items) if (_dir(cond, i) / "yourmt3_raw.json").exists()]
    with ProcessPoolExecutor(WORKERS, initializer=_init, initargs=(cs,)) as pool:
        for model in MODELS:
            p = search(pool, list(range(len(cs))), model, "aligned")
            print(model, asdict(p), {k: round(v, 3) for k, v in evaluate(cs, model, "aligned", p, frames=False).items()},
                  flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["prepare", "run", "align", "fit"])
    parser.add_argument("--cond", nargs="*", default=list(CONDS), choices=CONDS)
    args = parser.parse_args()
    if args.stage == "prepare":
        for cond in args.cond:
            prepare_audio(cond, clips())
            prepare_features(cond, clips())
    elif args.stage == "align":
        align_report(args.cond)
    elif args.stage == "fit":
        fit(args.cond)
    else:
        run(args.cond)


def align_report(conds: list[str]) -> None:
    """对齐器的字起点误差（相对标注）。"""
    items = clips()
    for cond in conds:
        errs: dict[str, list[float]] = {}
        for i, clip in enumerate(items):
            if not (_dir(cond, i) / "em.npy").exists():
                continue
            c = Clip(cond, i, clip)
            errs.setdefault(c.lang, []).extend(a.start - o.start for a, o in zip(c.aligned, c.oracle))
        for lang, e in errs.items():
            e = np.array(e)
            print(f"{cond} {lang}: {len(e)} 字，偏差中位数 {np.median(e) * 1000:+.0f}ms，"
                  f"|误差| 中位数 {np.median(np.abs(e)) * 1000:.0f}ms，50ms 内 {np.mean(np.abs(e) < 0.05):.0%}，"
                  f"100ms 内 {np.mean(np.abs(e) < 0.1):.0%}")


if __name__ == "__main__":
    main()
