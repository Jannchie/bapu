"""换方法重扒一个声部，或只重扒几小节。

结果先存成候选（任务目录的 candidates/），和现在的比过、确认更好再用 --apply 换进 raw.json。
换下来的存成候选 previous，--apply previous 就换回去。手改过的声部不换：改动存在 edits.json，换了也显示不出来。
"""

import argparse
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path

import numpy as np

from . import audio, check, guitar, lead, pipeline, vocal
from .jobs import find_job, kind_of, read_meta
from .notes import Note

PREVIOUS = "previous"
MARGIN = 2.5  # 秒：只重扒几小节时，前后多听这么久

Method = Callable[[np.ndarray, int], pipeline.Transcribed]


def methods(part: str) -> tuple[str, dict[str, Method]]:
    """这个声部默认的方法，和能用的全部方法"""
    def sing(method: str, y: np.ndarray, sr: int) -> pipeline.Transcribed:
        r = vocal.both(y, sr, method)
        return pipeline.Transcribed(r.notes, r.tuning, r.detail)

    def play(method: str, y: np.ndarray, sr: int) -> pipeline.Transcribed:
        return pipeline.Transcribed(guitar.METHODS[method](y, sr))

    def solo(y: np.ndarray, sr: int) -> pipeline.Transcribed:
        contour, onset = lead.listen(y, sr)
        return pipeline.Transcribed(lead.transcribe(contour, onset), contour=contour)

    if part == "vocals":
        return vocal.DEFAULT, {k: partial(sing, k) for k in vocal.METHODS}
    if part == "guitar":
        return guitar.DEFAULT, {**{k: partial(play, k) for k in guitar.METHODS}, "lead": solo}  # lead 只适合单音旋律
    raise ValueError(f"{part} 没有别的方法可换，能重扒的是 vocals、guitar")


@dataclass
class Candidate:
    method: str
    notes: list[dict]
    tuning: float | None = None
    detail: list[dict] | None = None  # 保留经过音的版本，只有人声有

    def into(self, raw: dict, part: str) -> dict:
        detail = {k: v for k, v in (raw.get("detail") or {}).items() if k != part}
        if self.detail is not None:
            detail[part] = self.detail
        return {**raw, "parts": {**raw["parts"], part: self.notes}, "detail": detail,
                "tuning": raw["tuning"] if self.tuning is None else self.tuning}


def _dir(job: Path, part: str) -> Path:
    return job / "candidates" / part


def _save(job: Path, part: str, name: str, c: Candidate) -> None:
    folder = _dir(job, part)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.json").write_text(json.dumps(vars(c)), encoding="utf-8")


def _read(path: Path) -> Candidate:
    return Candidate(**json.loads(path.read_text(encoding="utf-8")))


def _stem(job: Path, part: str) -> Path:
    spec = next(p for p in pipeline.PARTS if p.id == part)
    return job / "stems" / f"{spec.stem}.wav"


def _sound(job: Path, part: str) -> tuple[np.ndarray, int]:
    """这个声部的分轨"""
    y, sr = audio.load(_stem(job, part), sr=44100, mono=True)
    return y[0], sr


def _fresh(path: Path, source: Path) -> bool:
    return path.is_file() and path.stat().st_mtime >= source.stat().st_mtime


def splice(old: list[Note], new: list[Note], start: float, end: float) -> list[Note]:
    """start 到 end 秒之间换成 new，其余照旧。前面拖进来的长音在 start 处截断"""
    before = [replace(n, offset=min(n.offset, start)) for n in old if n.onset < start]
    middle = [replace(n, offset=min(n.offset, end)) for n in new if start <= n.onset < end]
    return sorted([*before, *middle, *(n for n in old if n.onset >= end)], key=lambda n: (n.onset, n.pitch))


def redo(job: Path, part: str, method: str | None = None, bars: tuple[int, int] | None = None) -> None:
    """重扒，存成候选"""
    meta = read_meta(job)
    if kind_of(meta) != "audio":
        raise ValueError("这个任务不是从录音扒的")
    default, table = methods(part)
    method = method or default
    if method not in table:
        raise ValueError(f"没有 {method}，{part} 可以用 {'、'.join(table)}")
    y, sr = _sound(job, part)
    contour = None
    if bars is None:
        new = table[method](y, sr)
        contour = new.contour
        name = method
    else:
        arr = pipeline.compute(pipeline.load_raw(job), pipeline.options_of(meta))
        first, last = bars
        if not 1 <= first <= last <= len(arr.bars):
            raise ValueError(f"小节要在 1–{len(arr.bars)} 之间")
        start, end = arr.bar_times[first - 1], arr.bar_times[last]
        shift = max(0.0, start - MARGIN)
        found = table[method](y[int(shift * sr):int((end + MARGIN) * sr)], sr)

        def patch(old: list[dict], new: list[Note]) -> list[Note]:
            new = [replace(n, onset=n.onset + shift, offset=n.offset + shift) for n in new]
            return splice([Note(**n) for n in old], new, start, end)

        stored = pipeline.with_edits(pipeline.stored_raw(job), pipeline.read_edits(job))
        detail = (stored.get("detail") or {}).get(part)
        # 音准偏移是全曲的，几小节测不准，不换
        new = pipeline.Transcribed(patch(stored["parts"][part], found.notes), None,
                                   None if detail is None or found.detail is None else patch(detail, found.detail))
        name = f"{method}@{first}-{last}"
        # 认推弦、滑音要整条分轨的曲线，它和重扒哪几小节无关，存过就不再算
        if found.contour is not None and not _fresh(job / lead.CONTOUR, _stem(job, part)):
            contour = lead.listen(y, sr)[0]
    if contour is not None:
        contour.save(job / lead.CONTOUR)
    _save(job, part, name, Candidate(method, [n.to_dict() for n in new.notes], new.tuning,
                                      None if new.detail is None else [n.to_dict() for n in new.detail]))


def compare(job: Path, part: str) -> dict[str, dict]:
    """现在的和每个候选各项比较"""
    raw, opts = pipeline.load_raw(job), pipeline.options_of(read_meta(job))
    sound = _sound(job, part) if part == "guitar" else None

    def measure(raw: dict, *, judged: bool = True) -> dict:
        row = {"音": len(pipeline.raw_parts(raw, opts)[part]), "对得上": None, "可疑小节": None, "漏音": None}
        if judged:
            entry = check.check(job, raw, part)["parts"][0]
            bars = entry.get("bars", [])
            row |= {"对得上": entry.get("right"), "可疑小节": len(bars),
                    "漏音": sum(x["kind"] == "missing" for b in bars for x in b["issues"])}
        if sound:
            row["不可能的音"] = guitar.count_impossible([Note(**n) for n in raw["parts"][part]], *sound)
        return row

    out = {"现在": measure(raw)}
    for path in sorted(_dir(job, part).glob("*.json")):
        c = _read(path)
        # 吉他核对用的就是 basic-pitch，自己和自己当然对得上
        out[path.stem] = measure(c.into(raw, part), judged=not (part == "guitar" and c.method == "basic_pitch"))
    return out


def apply(job: Path, part: str, name: str) -> dict:
    """把候选换进 raw.json 并重新编排。返回编排结果"""
    path = _dir(job, part) / f"{name}.json"
    if not path.is_file():
        raise ValueError(f"没有候选 {name}，先不带 --apply 跑一次")
    if part in pipeline.read_edits(job):
        raise ValueError("这个声部手改过，没有替换。要替换先在界面上恢复成转写结果")
    stored = pipeline.stored_raw(job)
    new = _read(path)
    _save(job, part, PREVIOUS, Candidate(PREVIOUS, stored["parts"][part], stored["tuning"], (stored.get("detail") or {}).get(part)))
    (job / "raw.json").write_text(json.dumps(new.into(stored, part)), encoding="utf-8")
    return pipeline.arrange(pipeline.load_raw(job), job, pipeline.options_of(read_meta(job)), exports=False)


def table_text(rows: dict[str, dict]) -> str:
    lines = []
    for name, row in rows.items():
        cells = [f"{k} {'不算数' if v is None else f'{v:.0%}' if isinstance(v, float) else v}" for k, v in row.items()]
        lines.append(f"{name}：{'，'.join(cells)}")
    return "\n".join(lines)


def _bars(text: str) -> tuple[int, int]:
    first, _, last = text.partition("-")
    return int(first), int(last or first)


def main() -> None:
    parser = argparse.ArgumentParser(prog="bapu-redo", description="换方法重扒一个声部，先存成候选，--apply 才替换")
    parser.add_argument("job", help="任务 id，或任务目录")
    parser.add_argument("part", help="vocals 或 guitar")
    parser.add_argument("--method", help="转写方法，默认用这个声部的默认方法")
    parser.add_argument("--bars", type=_bars, help="只重扒这几小节，如 5-8")
    parser.add_argument("--apply", metavar="候选", help=f"换成这个候选；{PREVIOUS} 是换回上一次的")
    args = parser.parse_args()
    job = find_job(args.job)
    try:
        if args.apply:
            result = apply(job, args.part, args.apply)
            print(f"已换成 {args.apply}，现在 {len(result['bars'])} 小节，调性 {result['key']['name']}。换回去：--apply {PREVIOUS}")
            return
        redo(job, args.part, args.method, args.bars)
        print(table_text(compare(job, args.part)))
    except ValueError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
