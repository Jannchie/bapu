"""核对命令（bapu.check）的评测：错处能指出多少，对的地方误报多少。

按小节算（没有小节线的数据集按 2 秒一段）。三项：
  vocals  MIR-ST500 的 16 首主唱分轨。标准答案直接核对，标记的段都算误报（标准答案自己也有错，所以是上限）；
          再核对各转写器的真实输出，谱面和标准答案差了 0.3 秒以上的段算真错
  guitar  GuitarSet 05 号吉他手 60 段。标准答案的误报；随机改掉一成的音（差 1–3 个半音），能指出多少
  yaoban  《耀斑》没修过的旧谱，拿改过的当标准答案。改的时候多半参考过同一条 CREPE 曲线，数字会偏高

用法：
  uv run python scripts/eval_check.py [vocals guitar yaoban]
"""

import json
import random
import sys
from itertools import pairwise
from pathlib import Path

import numpy as np
from scipy.ndimage import binary_opening

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).resolve().parent)]

from eval_guitar import load_gt

from bapu import audio, check, pipeline, poly
from bapu.jobs import JOBS, ROOT, read_meta

CACHE = ROOT / "out/check"
WINDOW = 2.0


def cached(name: str, make) -> dict:
    path = CACHE / f"{name}.npz"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(path, **make())
    return dict(np.load(path))


def mask(bars: list[dict], n: int) -> np.ndarray:
    out = np.zeros(n, bool)
    out[[b["bar"] - 1 for b in bars]] = True
    return out


def flagged(issues: list, times: list[float]) -> np.ndarray:
    n = len(times) - 1
    return mask(check.by_bar(issues, times, [4] * n), n)


def differs(ref: list, est: list, times: list[float]) -> np.ndarray:
    """每段里两份谱音高不同（含一边没有音）的秒数，短于 0.2 秒的当作起止时间的出入"""
    def paint(notes: list) -> np.ndarray:
        roll = np.zeros(round(times[-1] / check.FRAME) + 1, int)
        for a, b, p in notes:
            roll[round(a / check.FRAME):round(b / check.FRAME)] = p
        return roll
    bad = binary_opening(paint(ref) != paint(est), np.ones(20))
    return np.array([bad[round(a / check.FRAME):round(b / check.FRAME)].sum() * check.FRAME for a, b in pairwise(times)])


def score(name: str, flag: np.ndarray, bad: np.ndarray) -> None:
    real, big = bad >= 0.3, bad >= 0.8
    print(f"{name:18} 标记 {flag.mean():.0%}  真错 {real.mean():.0%}  标记里真错 {real[flag].mean():.0%}  "
          f"指出真错 {flag[real].mean():.0%}  其中错 0.8 秒以上的 {flag[big].mean():.0%}")


def windows(duration: float) -> list[float]:
    return [*np.arange(0, duration, WINDOW), duration]


def vocals() -> None:
    truth = json.loads((ROOT / "data/MIR-ST500/MIR-ST500_corrected.json").read_text(encoding="utf-8"))
    clean, found = [], {}
    for d in sorted((ROOT / "out/mirst500").glob("*/lead.wav")):
        def make(path: Path = d) -> dict:
            y, sr = audio.load(path, sr=44100, mono=True)
            return check.pitch_curve(y[0], sr)
        curve = check.Curve(**cached(f"vocals/{d.parent.name}", make))
        ref = [(a, b, int(p)) for a, b, p in truth[d.parent.name]]
        length = len(curve.midi) * check.FRAME
        times = windows(length)
        clean.append(flagged(check.check_line(ref, curve, length)[0], times))
        for method in ("yourmt3", "some", "rosvot", "basic_pitch"):
            path = d.with_name(f"{method}_lead.json")
            if path.exists():
                est = [(n["onset"], n["offset"], n["pitch"]) for n in json.loads(path.read_text(encoding="utf-8"))]
                got = found.setdefault(method, ([], []))
                got[0].append(flagged(check.check_line(est, curve, length)[0], times))
                got[1].append(differs(ref, est, times))
    print(f"人声：标准答案误报 {np.concatenate(clean).mean():.0%}")
    for method, (flag, bad) in found.items():
        score(method, np.concatenate(flag), np.concatenate(bad))


def guitar() -> None:
    random.seed(1)
    clean, notes, caught = [], 0, 0
    for jams in sorted((ROOT / "data/GuitarSet/annotation").glob("05_*.jams")):
        def make(stem: str = jams.stem) -> dict:
            y, sr = audio.load(ROOT / f"data/GuitarSet/audio_mono-mic/{stem}_mic.wav", sr=44100, mono=True)
            p = poly.infer(y[0], sr)
            return {"note": p.note, "onset": p.onset, "times": p.times}
        post = poly.Posteriors(**cached(f"guitar/{jams.stem}", make), contour=np.empty(0))
        ref = [n[:3] for n in load_gt(jams)]
        times = windows(float(post.times[-1]))
        clean.append(flagged(check.check_poly(ref, post, alone=True)[0], times))
        est = list(ref)
        picks = random.sample(range(len(ref)), max(1, len(ref) // 10))
        for i in picks:
            a, b, p = est[i]
            est[i] = (a, b, p + random.choice((-3, -2, -1, 1, 2, 3)))
        issues = {(x.start, x.wrote) for x in check.check_poly(est, post, alone=True)[0]}
        notes += len(picks)
        caught += sum((est[i][0], est[i][2]) in issues for i in picks)
    print(f"吉他：标准答案误报 {np.concatenate(clean).mean():.0%} 的段；改错的 {notes} 个音指出 {caught / notes:.0%}")


def yaoban() -> None:
    for job, old in (("bb9f0295f79d", "climax"), ("ccb9669096d9", "full")):
        d, path = JOBS / job, ROOT / f"out/yaoban-backup/{old}_raw.json"
        opts = pipeline.options_of(read_meta(d))
        before, after = (pipeline.compute(r, opts) for r in (json.loads(path.read_text(encoding="utf-8")), pipeline.load_raw(d)))
        times = [b.time for b in before.bars] + [before.raw["duration"]]
        report = check.check(d, path, "vocals")["parts"][0]
        score(f"耀斑 {old}", mask(report["bars"], len(before.bars)), differs(check.written(after, "vocals"), check.written(before, "vocals"), times))


if __name__ == "__main__":
    for name in sys.argv[1:] or ("vocals", "guitar", "yaoban"):
        {"vocals": vocals, "guitar": guitar, "yaoban": yaoban}[name]()
