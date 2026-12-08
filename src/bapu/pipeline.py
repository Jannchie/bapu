"""扒谱主流程。

分两段：
  transcribe()  跑模型（分离、节拍、音高），结果存成 raw.json，耗时
  arrange()     调性/和弦/量化，写 analysis.json；改速度倍数、拍号、强拍位置时只重跑这一段。
                供下载的文件（MIDI、MusicXML…）由 export_files() 写：命令行跟着 arrange 一起写，界面等到下载时
                才用 ensure_export() 补。文件在就是和当前选项对得上的，过期的在重新编排时就删掉了
"""

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path

import numpy as np

from . import alphatex, audio, beats, chords, export, guitar, key, poly, score, separate, tab, vocal
from .beats import BeatGrid
from .chords import Chord
from .key import Key
from .theory import chord_degree, chord_symbol
from .notes import Note

Progress = Callable[[str, float], None]

# raw.json 的格式版本：分轨或转写方式变了就加一，旧缓存会重新跑模型
RAW_VERSION = 7


@dataclass
class Transcribed:
    notes: list[Note]
    tuning: float | None = None  # 全曲音准偏移（半音），只有人声模型测得出
    detail: list[Note] | None = None  # 保留快速经过音的版本，Options.detail 时代替 notes


# 转写方法：(声部设定, 分轨的单声道音频, 采样率) → 转写结果
Transcriber = Callable[["PartSpec", np.ndarray, int], Transcribed]


def _transcribe_poly(spec: "PartSpec", y: np.ndarray, sr: int) -> Transcribed:
    """通用多音模型（basic-pitch）：只留 spec.range 里的音，单音声部再单音化。"""
    lo, hi = spec.range
    post = poly.infer(y, sr)
    notes = poly.to_notes(post, min_pitch=lo, max_pitch=hi,
                          onset_thresh=0.5 if spec.mono else 0.55,
                          frame_thresh=0.3 if spec.mono else 0.35)
    notes = poly.drop_bleed(notes, y, sr)
    if spec.mono:
        notes = poly.monophonize(notes)
    return Transcribed(notes)


def _transcribe_vocal(spec: "PartSpec", y: np.ndarray, sr: int) -> Transcribed:
    notes, tuning, detail = vocal.transcribe_both(y, sr)
    return Transcribed(notes, tuning, detail)


def _transcribe_guitar(spec: "PartSpec", y: np.ndarray, sr: int) -> Transcribed:
    return Transcribed(guitar.transcribe(y, sr))


@dataclass(frozen=True)
class PartSpec:
    """一个转写声部的全部设定。加声部、换转写方法、音色或调弦只改 PARTS 这张表。"""

    id: str
    label: str  # 声部的中文名：乐谱里的轨名，界面上也用它
    stem: str  # 用哪一轨分轨转写
    program: int  # General MIDI 音色
    transcribe: Transcriber = _transcribe_poly  # 转写方法
    # 编排里的角色，每个角色正好一个声部。
    # melody：旋律，简谱、MusicXML、旋律 MIDI 写的都是它，定调时权重最高，必须是单音声部；
    # bass：低音，和弦的转位看它，定调时也算
    role: str | None = None
    mono: bool = False  # 单音声部：量化成一条旋律线，排进小节（简谱、五线谱用）
    range: tuple[int, int] | None = None  # 通用模型转写时保留的音域（MIDI），超出的多半是分离残留或泛音；人声、吉他有专用模型，不用
    tuning: tuple[int, ...] | None = None  # 六线谱的调弦；None 的轨只能显示五线谱和简谱
    clef: str = "G2"  # alphaTex 谱号：G2 高音、F4 低音。MusicXML 用同一个
    harmony: bool = False  # 估计调性时算进和声
    chord_weight: float = 0.0  # 和弦识别里的权重，0 为不参与


# 顺序就是转写、MIDI 轨和乐谱轨的顺序
PARTS = (
    # 主唱旋律，只用 karaoke 模型拆出来的 lead；也排吉他指法，可以当吉他谱弹。音色：合成人声
    PartSpec("vocals", "人声", "lead", 54, _transcribe_vocal, role="melody", mono=True, tuning=tab.GUITAR),
    PartSpec("bass", "贝斯", "bass", 33, role="bass", mono=True, range=(24, 60), tuning=tab.BASS, clef="F4"),  # 电贝斯
    # 过载吉他
    PartSpec("guitar", "吉他", "guitar", 29, _transcribe_guitar, tuning=tab.GUITAR, harmony=True, chord_weight=1.0),
    PartSpec("piano", "钢琴", "piano", 0, range=(21, 108), harmony=True, chord_weight=1.0),
    # other 里常混着旋律乐器、合成器音效，和弦识别里降权。音色：弦乐
    PartSpec("other", "其他", "other", 48, range=(28, 100), harmony=True, chord_weight=0.5),
)


def _with_role(role: str) -> PartSpec:
    (spec,) = (p for p in PARTS if p.role == role)
    return spec


MELODY, BASS = _with_role("melody"), _with_role("bass")
assert MELODY.mono, "旋律要排进小节，必须是单音声部"

SILENT_DB = -30.0  # 分轨比原曲低这么多就当作没有这件乐器，不转写
ACCOMPANIMENT = "accompaniment"  # 伴奏：人声以外的分轨加起来，和分轨存在一起（stems/accompaniment.wav）


def _noop(stage: str, frac: float) -> None:
    pass


# ---------------------------------------------------------------- 第一段：模型


def transcribe(src: str | Path, out_dir: str | Path, progress: Progress = _noop) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stems_dir = out / "stems"

    progress("读取音频", 0.0)
    y, sr = audio.load(src, sr=44100, mono=False)
    duration = y.shape[1] / sr

    stems: dict[str, np.ndarray] = {}
    if all((stems_dir / f"{s}.wav").exists() for s in separate.STEMS):
        for s in separate.STEMS:
            stems[s], _ = audio.load(stems_dir / f"{s}.wav", sr=44100)
    else:
        progress("分离声部", 0.05)
        stems = separate.separate(y, sr)
        for name, s in stems.items():
            audio.save(stems_dir / f"{name}.wav", s, sr)
        accomp = sum(stems[s] for s in separate.STEMS if s not in separate.VOCAL_STEMS)
        audio.save(stems_dir / f"{ACCOMPANIMENT}.wav", accomp, sr)

    progress("节拍分析", 0.45)
    mono22 = audio.to_mono(audio.load(src, sr=22050, mono=True)[0])
    raw_beats, raw_downbeats = beats.track(mono22, 22050)

    parts: dict[str, list[Note]] = {}
    detail: dict[str, list[Note]] = {}
    tuning = 0.0
    mix_db = _rms_db(audio.to_mono(y))
    for i, spec in enumerate(PARTS):
        name = spec.id
        progress(f"音高识别：{name}", 0.55 + 0.08 * i)
        mono = audio.to_mono(stems[spec.stem])
        if _rms_db(mono) - mix_db < SILENT_DB:
            parts[name] = []
            continue
        t = spec.transcribe(spec, mono, sr)
        parts[name] = t.notes
        if t.tuning is not None:
            tuning = t.tuning
        if t.detail is not None:
            detail[name] = t.detail

    raw = {
        "version": RAW_VERSION,
        "stems": list(separate.STEMS),
        "source": str(src),
        "duration": duration,
        "raw_beats": raw_beats.tolist(),
        "raw_downbeats": raw_downbeats.tolist(),
        "tuning": tuning,
        "parts": {k: [n.to_dict() for n in v] for k, v in parts.items()},
        "detail": {k: [n.to_dict() for n in v] for k, v in detail.items()},
    }
    (out / "raw.json").write_text(json.dumps(raw), encoding="utf-8")
    progress("完成转写", 0.95)
    return raw


def _rms_db(y: np.ndarray) -> float:
    return float(20 * np.log10(np.sqrt(np.mean(y**2)) + 1e-9))


# ---------------------------------------------------------------- 第二段：编排与导出


@dataclass
class Options:
    tempo_factor: float = 1.0  # 0.5：拍子合并（半速）；2：每拍一分为二（倍速）
    beats_per_bar: int | None = None  # None 为自动
    bar_shift: int = 0  # 小节线整体后移几拍
    key_override: str | None = None  # 如 "Eb"、"Cm"
    detail: bool = False  # 人声保留快速经过音（见 vocal.DETAIL）
    title: str = ""


def _use_detail(raw: dict, opts: Options | None) -> bool:
    return bool(opts and opts.detail and raw.get("detail"))


def raw_parts(raw: dict, opts: Options | None = None) -> dict[str, list[dict]]:
    """raw.json 里各声部的音符；opts.detail 时有细节版本的声部换成细节版本。"""
    parts = dict(raw["parts"])
    if _use_detail(raw, opts):
        parts.update(raw["detail"])
    return parts


def notes_version(raw: dict, opts: Options | None = None) -> str:
    """raw_parts 给的是哪一版音符。写进 analysis.json，前端看它变了才重取 /parts。"""
    return "detail" if _use_detail(raw, opts) else "default"


def _rescale_beats(b: np.ndarray, factor: float) -> np.ndarray:
    if factor == 0.5:
        return b[::2]
    if factor == 2:
        mid = (b[:-1] + b[1:]) / 2
        return np.sort(np.concatenate([b, mid]))
    return b


def _parse_key(s: str) -> Key:
    minor = s.endswith("m")
    name = s[:-1] if minor else s
    return Key(key.PC_NAMES[name], "minor" if minor else "major", 1.0)


@dataclass
class Arrangement:
    """一次编排的结果：analysis.json 和各个导出文件都从它生成。"""

    raw: dict
    title: str
    grid: BeatGrid
    key: Key
    chords: list[Chord]
    bars: list[score.Bar]
    parts: dict[str, list[Note]]
    lines: dict[str, list[tuple[int, int, int]]]  # 单音声部的量化结果（score.quantize_line）
    triplets: dict[str, set[int]]  # 单音声部用三连音网格的拍
    notes_version: str  # 见 notes_version()

    @cached_property
    def tex(self) -> str | None:
        """alphaTex 乐谱。排指法要一点时间，analysis.json 和 score.alphatex 共用这一份。"""
        return alphatex.write(_score_tracks(self), self.bars, self.grid.tempo, self.title, self.key)


def compute(raw: dict, opts: Options | None = None) -> Arrangement:
    """编排：只算不写文件。"""
    opts = opts or Options()
    parts = {k: [Note(**n) for n in v] for k, v in raw_parts(raw, opts).items()}
    melody, bass = parts.get(MELODY.id, []), parts.get(BASS.id, [])
    harmony = [n for p in PARTS if p.harmony for n in parts.get(p.id, [])]
    chord_notes = [replace(n, velocity=max(1, round(n.velocity * p.chord_weight)))
                   for p in PARTS if p.chord_weight for n in parts.get(p.id, [])]

    raw_beats = beats.regularize(np.array(raw["raw_beats"]))
    raw_beats = _rescale_beats(raw_beats, opts.tempo_factor)
    grid_beats = beats.extend(raw_beats, raw["duration"])
    segs = np.stack([grid_beats[:-1], grid_beats[1:]], axis=1)
    beat_chroma = chords.notes_chroma(chord_notes + bass, segs)
    grid = beats.build_grid(grid_beats, np.array(raw["raw_downbeats"]), opts.beats_per_bar, beat_chroma)
    if opts.bar_shift:
        grid = BeatGrid(grid.beats, grid.beats_per_bar,
                        _shift_bars(grid.bar_starts, opts.bar_shift, grid.beats_per_bar, len(grid.beats)))

    chord_list = chords.recognize(grid, chord_notes, bass)
    if opts.key_override:
        k = _parse_key(opts.key_override)
    else:
        k = key.estimate(melody, bass, harmony, downbeat_times=grid.beats[grid.bar_starts])
        k = _refine_mode_with_chords(k, chord_list)

    bars = score.make_bars(grid)
    lines, triplets = {}, {}
    for p in PARTS:
        if not p.mono:
            continue
        notes = parts.get(p.id, [])
        lines[p.id], triplets[p.id] = score.quantize_line(notes, grid)
        score.layout_part(bars, p.id, lines[p.id], triplets[p.id])
    score.layout_chords(bars, score.quantize_chords(chord_list, grid))
    bars = score.drop_empty_pickup(bars)

    title = opts.title or Path(raw["source"]).stem
    return Arrangement(raw, title, grid, k, chord_list, bars, parts, lines, triplets, notes_version(raw, opts))


def arrange(raw: dict, out_dir: str | Path, opts: Options | None = None, exports: bool = True) -> dict:
    """编排并写 analysis.json，返回它的内容。

    exports=False 时不写供下载的文件：MusicXML 和 MIDI 占了编排八成以上的时间，界面改选项时用不到。
    旧的导出文件这时已经和选项对不上，直接删掉，下载时由 ensure_export() 按当时的选项补。
    """
    arr = compute(raw, opts)
    out = Path(out_dir)
    if exports:
        export_files(arr, out)
    else:
        for name in EXPORTS:
            (out / name).unlink(missing_ok=True)
    result = _to_json(arr)
    # analysis.json 最后写：有它就表示这次编排完整结束了
    (out / "analysis.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return result


def _write_transcription_mid(arr: Arrangement, path: Path) -> None:
    export.write_midi(path, arr.grid, [p for p in PARTS if p.id in arr.parts], arr.parts)


def _write_melody_mid(arr: Arrangement, path: Path) -> None:
    export.write_midi(path, arr.grid, [MELODY], arr.parts, quantized={MELODY.id: arr.lines[MELODY.id]})


def _write_musicxml(arr: Arrangement, path: Path) -> None:
    export.write_musicxml(path, arr.bars, arr.key, arr.grid.tempo, arr.title, [MELODY])


def _write_alphatex(arr: Arrangement, path: Path) -> None:
    if arr.tex:
        path.write_text(arr.tex, encoding="utf-8")
    else:
        path.unlink(missing_ok=True)


def _write_jianpu(arr: Arrangement, path: Path) -> None:
    path.write_text(export.jianpu_text(arr.bars, arr.key, MELODY.id, arr.grid.tempo, arr.title), encoding="utf-8")


def _write_chords(arr: Arrangement, path: Path) -> None:
    path.write_text(export.chord_chart(arr.bars, arr.key, arr.grid.tempo, arr.title), encoding="utf-8")


@dataclass(frozen=True)
class Export:
    label: str  # 下载菜单里的名字
    write: Callable[[Arrangement, Path], None]


# 供下载的文件：文件名 → 名字和写法。加一种导出只改这张表，顺序就是下载菜单里的顺序
EXPORTS: dict[str, Export] = {
    "melody_quantized.mid": Export("旋律 MIDI（已量化）", _write_melody_mid),
    "transcription.mid": Export("全部声部 MIDI", _write_transcription_mid),
    "score.musicxml": Export("MusicXML 五线谱", _write_musicxml),
    "score.alphatex": Export("alphaTex 乐谱（全部声部）", _write_alphatex),
    "jianpu.txt": Export("简谱文本", _write_jianpu),
    "chords.txt": Export("和弦级数谱", _write_chords),
}


def export_files(arr: Arrangement, out_dir: str | Path, names: Iterable[str] | None = None) -> None:
    """写供下载的文件，names 不给就全写。"""
    out = Path(out_dir)
    for name in EXPORTS if names is None else names:
        EXPORTS[name].write(arr, out / name)


def ensure_export(load_raw: Callable[[], dict], out_dir: str | Path, name: str, opts: Options | None = None) -> None:
    """导出文件不在（重新编排时删了，或者从没写过）就按 opts 补写这一个。文件在时不读 raw.json。"""
    out = Path(out_dir)
    if not (out / name).exists():
        export_files(compute(load_raw(), opts), out, [name])


def _score_tracks(arr: Arrangement) -> list[alphatex.Track]:
    """单音声部用简谱同一份量化结果（连三连音的拍一起）；人声也排吉他指法，可以当吉他谱弹。"""
    out = []
    for p in PARTS:
        if p.mono:
            events = tab.line_events(arr.lines[p.id], p.tuning)
        else:
            events = tab.quantize(arr.parts.get(p.id, []), arr.grid, p.tuning)
        if p.tuning:
            tab.assign_fingering(events, p.tuning)
        out.append(alphatex.Track(p.id, p.label, events, p.program, p.tuning, p.clef, arr.triplets.get(p.id, frozenset())))
    return out


def _shift_bars(starts: np.ndarray, shift: int, bpb: int, n_beats: int) -> np.ndarray:
    s = starts + shift
    # 最后一个小节线可能就在末尾几拍上，后移会挪出拍网格
    s = s[(s >= 0) & (s < n_beats)]
    if len(s) and s[0] >= bpb:
        s = np.concatenate([[s[0] - bpb], s])
    return s


def _refine_mode_with_chords(k: Key, chord_list: list[Chord]) -> Key:
    """关系大小调二选一：看大调主和弦(I)和小调主和弦(vi)谁占的时间长、谁出现在结尾。"""
    rel_major = k.major_tonic
    rel_minor = (rel_major + 9) % 12
    maj_t = sum(c.end - c.start for c in chord_list if c.root == rel_major and c.quality in ("maj", "maj7"))
    min_t = sum(c.end - c.start for c in chord_list if c.root == rel_minor and c.quality in ("min", "min7"))
    real = [c for c in chord_list if c.root is not None]
    if real:
        last = real[-1]
        if last.root == rel_major:
            maj_t *= 1.3
        elif last.root == rel_minor:
            min_t *= 1.3
    if maj_t > 1.25 * min_t and k.mode == "minor":
        return Key(rel_major, "major", k.confidence * 0.8)
    if min_t > 1.25 * maj_t and k.mode == "major":
        return Key(rel_minor, "minor", k.confidence * 0.8)
    return k


def _to_json(arr: Arrangement) -> dict:
    raw, grid, k = arr.raw, arr.grid, arr.key
    bar_json = []
    for bar in arr.bars:
        bar_json.append({
            "index": bar.index, "start_beat": bar.start_beat, "beats": bar.beats, "time": bar.time,
            "pickup": bar.pickup, "events": {name: [e.to_dict() for e in evs] for name, evs in bar.events.items()},
            "chords": [{**c.chord.to_dict(), "start": c.start, "time": c.chord.start, "symbol": chord_symbol(c.chord, k),
                        "degree": chord_degree(c.chord, k)} for c in bar.chords],
        })
    result = {
        "title": arr.title,
        "stems": raw.get("stems", ["vocals", "drums", "bass", "other"]),
        "duration": raw["duration"],
        "tuning": raw["tuning"],
        "key": k.to_dict(),
        "tempo": grid.tempo,
        "grid": grid.to_dict(),
        "ticks_per_beat": score.TPB,
        "notes_version": arr.notes_version,
        # 有没有「保留经过音」的版本可选：旧任务没有，手改过的声部也不再用
        "detail_available": bool(raw.get("detail")),
        "chords": [c.to_dict() | {"symbol": chord_symbol(c, k), "degree": chord_degree(c, k)} for c in arr.chords],
        "bars": bar_json,
    }
    if arr.tex:
        result["alphatex"] = arr.tex
    return result


EDITS = "edits.json"  # 手改过的声部：声部 id → 改后的全部音符，和 raw.json 放在一起


def read_edits(out_dir: str | Path) -> dict[str, list[dict]]:
    p = Path(out_dir) / EDITS
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def with_edits(raw: dict, edits: dict[str, list[dict]]) -> dict:
    """把手改的声部换进 raw：改过的声部整个用改后的音符，细节版本也不再用（改的是用户眼前那一版）。

    改动只存音符本身，重新跑模型后照样套得上。
    """
    edits = {k: v for k, v in edits.items() if k in raw["parts"]}
    if not edits:
        return raw
    detail = {k: v for k, v in (raw.get("detail") or {}).items() if k not in edits}
    return {**raw, "parts": {**raw["parts"], **edits}, "detail": detail}


def load_raw(out_dir: str | Path, edits: bool = True) -> dict:
    """读 raw.json；edits 时手改的声部换进去。读 raw.json 都走这里"""
    raw = json.loads((Path(out_dir) / "raw.json").read_text(encoding="utf-8"))
    return with_edits(raw, read_edits(out_dir)) if edits else raw


def _mono(notes: list[dict]) -> list[dict]:
    """排序、去掉空音，重叠的前一个截到后一个起点：旋律必须是单音"""
    notes = sorted((n for n in notes if n["offset"] > n["onset"]), key=lambda n: n["onset"])
    for a, b in zip(notes, notes[1:]):
        a["offset"] = min(a["offset"], b["onset"])
    return [n for n in notes if n["offset"] > n["onset"]]


def _same_notes(a: list[dict], b: list[dict]) -> bool:
    key = ("onset", "offset", "pitch", "velocity")
    return len(a) == len(b) and all(abs(x[k] - y[k]) < 1e-6 for x, y in zip(a, b) for k in key)


def set_edit(out_dir: str | Path, part: str, notes: list[dict] | None, opts: Options | None = None) -> dict:
    """手改一个声部的音符；notes 为 None 时恢复模型结果。改回和模型结果（opts 下用户看到的那一版）一样时也当作恢复。

    返回套上改动的 raw。
    """
    raw = load_raw(out_dir, edits=False)
    if part not in raw["parts"]:
        raise KeyError(part)
    edits = read_edits(out_dir)
    if notes is not None and next(p for p in PARTS if p.id == part).mono:
        notes = _mono(notes)
    if notes is None or _same_notes(notes, raw_parts(raw, opts)[part]):
        edits.pop(part, None)
    else:
        edits[part] = notes
    path = Path(out_dir) / EDITS
    if edits:
        path.write_text(json.dumps(edits), encoding="utf-8")
    else:
        path.unlink(missing_ok=True)
    return with_edits(raw, edits)


def load_or_transcribe(src: str | Path, out_dir: str | Path, progress: Progress = _noop) -> dict:
    """有当前版本的 raw.json 就直接用，否则重跑模型。手改的声部换进去。"""
    if (Path(out_dir) / "raw.json").exists():
        raw = load_raw(out_dir)
        if raw.get("version") == RAW_VERSION:
            return raw
    return with_edits(transcribe(src, out_dir, progress), read_edits(out_dir))


def run(src: str | Path, out_dir: str | Path, opts: Options | None = None, progress: Progress = _noop) -> dict:
    out = Path(out_dir)
    raw = load_or_transcribe(src, out, progress)
    progress("编排导出", 0.97)
    result = arrange(raw, out, opts)
    progress("完成", 1.0)
    return result
