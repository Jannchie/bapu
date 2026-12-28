"""核对：拿扒出的谱和分轨的录音比，指出哪几小节可疑。只提供线索，不改谱。

依据要和转写用的模型不同才有意义：
  人声、贝斯      分轨的音高曲线（CREPE；「保留经过音」已经用它校正过，那样扒的核对会偏松）。谱上写的（量化后的）每个音，对应的时间里唱的是不是这个音高；唱了谱上没有的也报
  吉他、MIDI 声部  basic-pitch 逐帧的音高概率。谱上每个音起音那一刻，这个音高有没有在响
  钢琴、其他      扒的时候用的就是 basic-pitch，拿它核对等于自己查自己，不核对
MIDI 不是标准答案：它可能就是模型（甚至 basic-pitch）扒出来的，对得上说明不了什么，只有对不上算线索。
整个声部都对不上时标 unreliable：要么扒错了，要么这种音色两个模型都听不准，逐小节看没有意义。

门槛和准确度见 scripts/eval_check.py。没报的小节不等于对：起止时间、尾音、节奏写法、和弦名都查不出。
"""

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from itertools import pairwise
from pathlib import Path

import librosa
import numpy as np

from . import audio, melody, pipeline, poly, separate
from .jobs import audio_dir, find_job, read_meta

Written = tuple[float, float, int]  # 谱上的一个音：起、止（秒）、音高

CACHE = "check"  # 任务目录里放分轨和曲线的文件夹，删了会重算
FRAME = melody.FRAME
STEMS = tuple(s for s in separate.MIX_STEMS if s != "drums")

SILENT_DB = -35  # 最响处还不到它：歌里没有这个声部，分轨里只有串音
VOICED = 0.5  # 音高曲线的置信度到这么多才算有音高
QUIET_DB = 20  # 比最响处轻这么多就当作串音
OFF_PITCH = 0.8  # 半音：差这么多才算不是同一个音，滑音、颤音不算
NEAR = 0.1  # 秒：谱上的音前后这么久之内的声音算它的
MIN_GAP = 0.15  # 秒：漏掉的声音至少这么长才报
BAR_GAP = 0.3  # 秒：漏音、空音一小节里加起来到这么多才算可疑。错音有一个就算

HEARD = 0.2  # basic-pitch 的概率低于它：没有在响
WEAK = 0.4  # 低于它，而别的音清楚得多：多半写错了
CLEAR = 0.6
CLEARER = 1.6
OVERTONES = {12, 19, 24, 28, 31}

LEAST_RIGHT = 0.7  # 对得上的比例低于它，整个声部不可信


@dataclass
class Issue:
    kind: str  # wrong 写错；missing 有声音没写；silent 写了但没有声音
    start: float
    end: float
    wrote: int | None
    heard: list[int] = field(default_factory=list)  # 最像的排在前面


@dataclass
class Curve:
    """一条旋律的音高曲线，每 10ms 一帧"""

    midi: np.ndarray
    conf: np.ndarray
    db: np.ndarray

    def __post_init__(self) -> None:
        n = min(len(self.midi), len(self.conf), len(self.db))
        self.midi, self.conf, self.db = self.midi[:n].astype(float), self.conf[:n], self.db[:n]
        self.peak = peak = np.percentile(self.db, 99)
        self.voiced = (self.conf > VOICED) & (self.db > peak - QUIET_DB)
        self.audible = (self.conf > 0.3) & (self.db > peak - QUIET_DB - 6)
        self.midi -= melody.estimate_tuning(self.midi, self.voiced)
        near = np.lib.stride_tricks.sliding_window_view(np.pad(self.midi, 5, mode="edge"), 11)
        self.steady = self.voiced & (np.ptp(near, axis=1) < 1)  # 停在一个音高上，不在滑


def check_line(notes: Sequence[Written], curve: Curve, duration: float) -> tuple[list[Issue], float]:
    """单音声部，谱只到 duration 秒。返回问题，和唱出来的声音里谱上写对了的比例"""
    n = min(len(curve.midi), round(duration / FRAME))
    at = lambda t: int(np.clip(round(t / FRAME), 0, n))
    issues, steady = [], curve.steady[:n]
    written, right = np.zeros(n, bool), np.zeros(n, bool)
    for start, end, pitch in notes:
        a, b = at(start - NEAR), at(end + NEAR)
        written[a:b] = True
        right[a:b] |= np.abs(curve.midi[a:b] - pitch) < OFF_PITCH

        a, b = at(start), at(end)
        if b - a >= 8 and curve.audible[a:b].mean() < 0.2:
            issues.append(Issue("silent", start, end, pitch))
            continue
        # 音头音尾常带滑音，看中间一段
        edge = (end - start) / 5
        a, b = at(start + edge), at(end - edge) + 1
        core = curve.midi[a:b][curve.voiced[a:b]]
        if len(core) < 5 or abs(np.median(core) - pitch) < OFF_PITCH or np.ptp(np.percentile(core, (20, 80))) > 1.2:
            continue
        around = slice(max(0, a - 5), b + 5)
        if np.mean(np.abs(curve.midi[around][curve.voiced[around]] - pitch) < OFF_PITCH) <= 0.15:
            issues.append(Issue("wrong", start, end, pitch, [round(float(np.median(core)))]))
    for a, b in melody.runs(steady & ~written):
        if (b - a) * FRAME >= MIN_GAP:
            issues.append(Issue("missing", float(a * FRAME), float(b * FRAME), None, [round(float(np.median(curve.midi[a:b])))]))
    sung = steady.sum()
    return issues, float((steady & right).sum() / sung) if sung else 1.0


def _at_onset(start: float, end: float, post: poly.Posteriors) -> tuple[np.ndarray, np.ndarray]:
    """一个音起音那一刻 88 个键各自的 (在响的概率, 起音的概率)"""
    a, b = np.searchsorted(post.times, [start - 0.06, min(start + 0.12, max(end, start + 0.08))])
    a = min(a, len(post.times) - 1)
    b = max(b, a + 1)
    return post.note[a:b].max(0), post.onset[a:b].max(0)


def check_poly(notes: Sequence[Written], post: poly.Posteriors, *, alone: bool) -> tuple[list[Issue], float]:
    """多音声部，或混在别的声部里的一条线。返回问题，和谱上有依据的音的比例。

    alone：这一轨里只有这个声部。不是的话，谱上没有的音可能是别的声部的，不报
    """
    if not notes:
        return [], 1.0
    issues = []
    starts, ends, pitches = map(np.array, zip(*notes, strict=True))
    for start, end, pitch in notes:
        sounding, struck = _at_onset(start, end, post)
        together = set(pitches[np.abs(starts - start) < 0.06].tolist())
        clear = [int(k) + poly.LOWEST for k in np.argsort(-sounding) if sounding[k] >= CLEAR and struck[k] >= CLEAR]
        heard = [p for p in clear if p not in together]
        level = sounding[pitch - poly.LOWEST]
        other = max((sounding[p - poly.LOWEST] for p in heard if all(p - q not in OVERTONES for q in together)), default=0)
        if level < HEARD or (level < WEAK and other >= CLEARER * level):
            issues.append(Issue("wrong" if heard else "silent", start, end, pitch, heard[:3]))
    right = 1 - len(issues) / len(notes)
    if alone:
        for n in poly.to_notes(post, onset_thresh=0.7, frame_thresh=0.4, min_note_ms=150):
            if n.velocity < 64:
                continue
            apart = np.abs(pitches[(starts < n.offset + 0.05) & (ends > n.onset - NEAR)] - n.pitch)
            if not {0, *OVERTONES} & set(apart.tolist()):
                issues.append(Issue("missing", n.onset, n.offset, None, [n.pitch]))
    return issues, right


def _align(notes: Sequence[Written], post: poly.Posteriors) -> tuple[float, float]:
    """MIDI 和录音起音最齐时的 (像的程度, 要挪多少秒)"""
    def together(lag: float) -> float:
        k = np.searchsorted(post.times, [n[0] + lag for n in notes]).clip(1, len(post.times) - 2)
        keys = [n[2] - poly.LOWEST for n in notes]
        return float(np.mean(np.max([post.onset[k + d, keys] for d in (-1, 0, 1)], axis=0)))
    lag = float(max(np.arange(-15, 16) / 100, key=lambda x: (round(together(x), 3), -abs(x))))
    return together(lag), lag


# ---------------------------------------------------------------- 录音这边


def pitch_curve(y: np.ndarray, sr: int, fmin: float = 50) -> dict[str, np.ndarray]:
    """Curve 的三个字段，还没去调音"""
    midi, conf = melody.pitch_track(y, sr, fmin=fmin)
    return {"midi": midi, "conf": conf, "db": melody.loudness(y, sr)}


class Recording:
    """一个任务的分轨和从分轨算出的依据。算过的存在 check/，分轨变了重算"""

    def __init__(self, job: Path) -> None:
        self.job = job
        self._posteriors: dict[str, poly.Posteriors] = {}  # MIDI 的每个声部都要和各轨比一遍

    def stem(self, name: str) -> Path:
        if (self.job / "stems").is_dir():
            return self.job / "stems" / f"{name}.wav"
        path = self.job / CACHE / f"{name}.wav"  # 对照用的原曲没分过轨
        if not path.is_file():
            y, sr = audio.load(self.job / read_meta(self.job)["filename"], sr=separate.SR)
            for stem, s in separate.separate(y, sr).items():
                audio.save(path.with_name(f"{stem}.wav"), audio.to_mono(s), sr)
        return path

    def _cached(self, name: str, kind: str, make) -> dict[str, np.ndarray]:
        src, path = self.stem(name), self.job / CACHE / f"{name}_{kind}.npz"
        if not path.is_file() or path.stat().st_mtime < src.stat().st_mtime:
            y, sr = audio.load(src, sr=separate.SR, mono=True)
            path.parent.mkdir(exist_ok=True)
            np.savez_compressed(path, **make(y[0], sr))
        with np.load(path) as f:
            return dict(f)

    def curve(self, name: str) -> Curve:
        saved = self.job / pipeline.LEAD_F0  # 主唱的转写时已经算过
        if name == "lead" and saved.is_file() and saved.stat().st_mtime >= self.stem(name).stat().st_mtime:
            with np.load(saved) as f:
                if "db" in f:
                    return Curve(f["midi"], f["conf"], f["db"])
        return Curve(**self._cached(name, "pitch", lambda y, sr: pitch_curve(y, sr, fmin=35 if name == "bass" else 50)))

    def posteriors(self, name: str) -> poly.Posteriors:
        def make(y: np.ndarray, sr: int) -> dict:
            post = poly.infer(y, sr)
            return {"note": post.note.astype(np.float16), "onset": post.onset.astype(np.float16)}
        if name not in self._posteriors:
            got = self._cached(name, "notes", make)
            times = poly.model_frames_to_time(len(got["note"]))
            self._posteriors[name] = poly.Posteriors(got["note"].astype(np.float32), got["onset"].astype(np.float32), np.empty(0), times)
        return self._posteriors[name]


# ---------------------------------------------------------------- 谱这边


def written(arr: pipeline.Arrangement, part: str) -> list[Written]:
    """谱上写的音。单音声部用量化后的，听到的错和量化的错都算"""
    if part in arr.lines:
        shift = 12 * arr.options.octave if part == pipeline.SOLO.id else 0  # 编排时整体移了八度的移回来
        t = arr.grid.beat_time
        return [(float(t(a / pipeline.score.TPB)), float(t(b / pipeline.score.TPB)), p - shift) for a, b, p in arr.lines[part]]
    return [(n.onset, n.offset, n.pitch) for n in arr.parts[part]]


def check(job: Path, raw: dict | None = None, only: str | None = None) -> dict:
    """核对一个任务。raw：换成另一份转写结果（raw.json 的格式）来核对，不动任务里的"""
    source = audio_dir(job)
    if source is None:
        raise ValueError("没有关联原曲，没法核对")
    opts = pipeline.options_of(read_meta(job))
    raw = raw or pipeline.load_raw(job)
    arr = pipeline.compute(raw, opts)
    if only and only == arr.source_id:  # 主旋律取自这个声部时，核对的是提取出来的主音
        only = pipeline.SOLO.id
    rec, midi = Recording(source), "midi_tracks" in raw
    times = arr.bar_times

    out = []
    specs = {p.id: p for p in pipeline.source_specs(raw)}
    for spec in (*specs.values(), pipeline.SOLO):
        if spec.drums or spec.id == arr.source_id or only not in (None, spec.id) or (not arr.parts.get(spec.id) and spec.role is None):
            continue
        entry: dict = {"id": spec.id, "label": spec.label}
        out.append(entry)
        solo = spec is pipeline.SOLO
        notes, lag = written(arr, spec.id), 0.0
        if midi:
            # 不按音色找：吉他弹的可能是原曲的人声，弦乐可能被分到吉他那轨
            _, lag, stem = max((*_align(notes, rec.posteriors(s)), s) for s in STEMS if rec.stem(s).is_file())
            notes, evidence = [(a + lag, b + lag, p) for a, b, p in notes], "poly"
        else:
            source_spec = specs[arr.source_id] if solo else spec
            stem, evidence = source_spec.stem, source_spec.evidence
        entry |= {"stem": stem, "notes": len(notes)}
        if evidence == "curve":
            curve = rec.curve(stem)
            if curve.peak < SILENT_DB:
                entry["skipped"] = "这一轨几乎没有声音"
                continue
            issues, right = check_line(notes, curve, raw["duration"])
        elif evidence == "poly":
            issues, right = check_poly(notes, rec.posteriors(stem), alone=not midi and not solo)
        else:
            entry["skipped"] = "扒这个声部和核对用的是同一个模型"
            continue
        entry |= {"right": round(right, 3), "lag": lag, "unreliable": right < LEAST_RIGHT,
                  "bars": by_bar(issues, [t + lag for t in times], [b.beats for b in arr.bars])}
    return {"title": arr.title, "bars": len(arr.bars), "midi": midi, "parts": out}


def by_bar(issues: list[Issue], times: list[float], beats: list[int]) -> list[dict]:
    """可疑的小节，按先后。bar 从 1 数，和谱上一样；beat 是这个问题在第几拍"""
    out = []
    for i, (a, b) in enumerate(pairwise(times)):
        # 漏掉的声音跨小节时两边都算，谱上写着的音只算在它开始的小节
        here = [x for x in issues if a - 0.02 <= x.start < b - 0.02 or (x.kind == "missing" and x.start < a and x.end > a + 0.02)]
        here.sort(key=lambda x: x.start)
        seconds = sum(min(x.end, b) - max(x.start, a) for x in here)
        if not any(x.kind == "wrong" for x in here) and seconds < BAR_GAP:
            continue
        found = []
        for x in here:
            part = (max(x.start, a) - a) / max(b - a, 1e-6)
            found.append({**asdict(x), "start": round(x.start, 2), "end": round(x.end, 2), "beat": round(1 + part * beats[i], 1)})
        out.append({"bar": i + 1, "start": round(a, 2), "end": round(b, 2), "seconds": round(seconds, 2), "issues": found})
    return out


# ---------------------------------------------------------------- 输出


def _name(pitch: int) -> str:
    return librosa.midi_to_note(pitch, unicode=True)


def describe(issue: dict) -> str:
    heard = "、".join(map(_name, issue["heard"]))
    if issue["kind"] == "missing":
        what = f"听到 {heard}，没写"
    elif issue["kind"] == "silent":
        what = f"写 {_name(issue['wrote'])}，听不到"
    else:
        what = f"写 {_name(issue['wrote'])}，听到 {heard}"
        if len(issue["heard"]) == 1 and (issue["heard"][0] - issue["wrote"]) % 12 == 0:
            what += "（只差八度，也可能是听错）"
    return f"第 {issue['beat']:g} 拍（{issue['start']:.2f} 秒）{what}"


def text(report: dict, top: int, *, detail: bool = False) -> str:
    """给人和 LLM 看的。每个声部最多列最可疑的 top 小节；不可信的声部只有 detail 才列"""
    lines = [f"{report['title']}，{report['bars']} 小节"]
    if report["midi"]:
        lines.append("这份谱来自 MIDI。如果它本来就是模型扒的，「对得上」不能说明正确，只有「对不上」算线索")
    for p in report["parts"]:
        head = f"\n{p['label']}（{p['id']}）"
        if "skipped" in p:
            lines.append(f"{head}：未核对，{p['skipped']}")
            continue
        if p["unreliable"]:
            state = "对不上的太多：要么整个扒错了，要么速度或编配和录音不同，要么这种音色听不准"
        else:
            state = f"{len(p['bars'])} 小节可疑" if p["bars"] else "没有和录音冲突的地方"
        lines.append(f"{head}：{p['notes']} 个音，对得上 {p['right']:.0%}，{state}")
        if p["unreliable"] and not detail:
            continue
        worst = sorted(sorted(p["bars"], key=lambda b: -b["seconds"])[:top], key=lambda b: b["bar"])
        for b in worst:
            lines.append(f"  第 {b['bar']} 小节")
            lines += [f"    {describe(x)}" for x in b["issues"][:8]]
            if len(b["issues"]) > 8:
                lines.append(f"    另有 {len(b['issues']) - 8} 处")
        if len(p["bars"]) > top:
            lines.append(f"  另有 {len(p['bars']) - top} 小节，加 --top 0 全列")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(prog="bapu-check", description="拿扒出的谱和录音比，指出可疑的小节")
    parser.add_argument("job", help="任务 id，或任务目录")
    parser.add_argument("--part", help="只核对一个声部，如 vocals、bass、guitar、solo")
    parser.add_argument("--raw", type=Path, help="核对另一次转写的结果（raw.json 格式），不动任务里的")
    parser.add_argument("--top", type=int, default=12, help="每个声部最多列几小节，0 是全部")
    parser.add_argument("--json", action="store_true", help="输出 JSON，含全部小节")
    args = parser.parse_args()
    job = find_job(args.job)
    try:
        report = check(job, json.loads(args.raw.read_text(encoding="utf-8")) if args.raw else None, args.part)
    except ValueError as e:
        sys.exit(str(e))
    print(json.dumps(report, ensure_ascii=False, indent=1) if args.json else text(report, args.top or 10**6, detail=bool(args.part)))


if __name__ == "__main__":
    main()
