"""扒谱主流程。

分两段：
  transcribe()  跑模型（分离、节拍、音高），结果存成 raw.json，耗时
  arrange()     调性/和弦/量化，写 analysis.json；改速度倍数、拍号、强拍位置时只重跑这一段。
                供下载的文件（MIDI、MusicXML…）由 export_files() 写：命令行跟着 arrange 一起写，界面等到下载时
                才用 ensure_export() 补。文件在就是和当前选项对得上的，过期的在重新编排时就删掉了
"""

import hashlib
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from functools import cached_property
from itertools import pairwise
from pathlib import Path

import numpy as np

from . import (
    alphatex,
    articulation,
    audio,
    beats,
    chords,
    export,
    guitar,
    key,
    lead,
    lyrics,
    melody,
    poly,
    score,
    separate,
    tab,
    vocal,
)
from .beats import BeatGrid
from .chords import Chord
from .key import Key
from .midi_input import extract, read_midi
from .notes import Note
from .theory import chord_degree, chord_symbol

Progress = Callable[[str, float], None]

# raw.json 的格式版本：分轨或转写方式变了就加一，旧缓存会重新跑模型
RAW_VERSION = 7


@dataclass
class Transcribed:
    notes: list[Note]
    tuning: float | None = None  # 全曲音准偏移（半音），只有人声模型测得出
    detail: list[Note] | None = None  # 保留快速经过音的版本，Options.detail 时代替 notes
    contour: articulation.Contour | None = None  # 主音吉他整段的音高曲线（lead.listen）
    curves: tuple | None = None  # 转写途中算好的 (melody.pitch_track, vocal.onset_envelope)，只有人声有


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
    r = vocal.transcribe_both(y, sr)
    return Transcribed(r.notes, r.tuning, r.detail, (r.f0, r.onset))


def _transcribe_guitar(spec: "PartSpec", y: np.ndarray, sr: int) -> Transcribed:
    return Transcribed(guitar.transcribe(y, sr))


DRUM_CHANNEL = 9  # General MIDI 的打击乐通道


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
    channel: int | None = None
    chord_weight: float = 0.0  # 和弦识别里的权重，0 为不参与
    evidence: str | None = None  # 核对（check.py）的依据，要和转写用的模型不同：curve 是 CREPE 音高曲线，poly 是 basic-pitch；None 不核对

    @property
    def drums(self) -> bool:
        return self.channel == DRUM_CHANNEL


# 顺序就是转写、MIDI 轨和乐谱轨的顺序
PARTS = (
    # 主唱旋律，只用 karaoke 模型拆出来的 lead；也排吉他指法，可以当吉他谱弹。音色：合成人声
    PartSpec("vocals", "人声", "lead", 54, _transcribe_vocal, role="melody", mono=True, tuning=tab.GUITAR, evidence="curve"),
    PartSpec("bass", "贝斯", "bass", 33, role="bass", mono=True, range=(24, 60), tuning=tab.BASS, clef="F4", evidence="curve"),  # 电贝斯
    # 过载吉他
    PartSpec("guitar", "吉他", "guitar", 29, _transcribe_guitar, tuning=tab.GUITAR, harmony=True, chord_weight=1.0, evidence="poly"),
    PartSpec("piano", "钢琴", "piano", 0, range=(21, 108), harmony=True, chord_weight=1.0),
    # other 里常混着旋律乐器、合成器音效，和弦识别里降权。音色：弦乐
    PartSpec("other", "其他", "other", 48, range=(28, 100), harmony=True, chord_weight=0.5),
)


def _with_role(role: str) -> PartSpec:
    (spec,) = (p for p in PARTS if p.role == role)
    return spec


MELODY, BASS = _with_role("melody"), _with_role("bass")
assert MELODY.mono, "旋律要排进小节，必须是单音声部"

SOLO = PartSpec("solo", "主音吉他", "", 27, mono=True, tuning=tab.GUITAR)


def source_specs(raw: dict) -> tuple[PartSpec, ...]:
    if "midi_tracks" not in raw:
        return PARTS
    return tuple(PartSpec(**track, stem="", harmony=track["channel"] != DRUM_CHANNEL,
                          chord_weight=0 if track["channel"] == DRUM_CHANNEL else 1)
                 for track in raw["midi_tracks"])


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
    decoded = Path(src)
    if decoded.suffix.lower() == ".m4a":
        progress("解码 M4A", 0.01)
        decoded = audio.decode_m4a(decoded, stems_dir)
    y, sr = audio.load(decoded, sr=44100, mono=False)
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
    mono22 = audio.to_mono(audio.load(decoded, sr=22050, mono=True)[0])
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
        if t.curves is not None:
            save_contour(out, mono, sr, *t.curves)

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
    bpm: float | None = None  # 指定速度：拍网格按它和实测速度之比最近的简单比例重采样（_speed），谱上写这个数；优先于 tempo_factor
    beats_per_bar: int | None = None  # None 为自动
    bar_shift: int = 0  # 小节线整体后移几拍
    key_override: str | None = None  # 如 "Eb"、"Cm"
    detail: bool = False  # 人声保留快速经过音（见 vocal.DETAIL）
    title: str = ""
    melody_source: str = ""
    melody_mode: str = "smooth"
    octave: int = 0
    max_fret: int = 22
    fewer_shifts: bool = True
    fewer_skips: bool = True
    string_overrides: dict[str, int] = field(default_factory=dict)
    # 主音吉他这个音怎么连到下一个："bend"、"slide"、"legato"，"" 是重新拨。键同 string_overrides
    link_overrides: dict[str, str] = field(default_factory=dict)


OVERRIDES = ("string_overrides", "link_overrides")  # 按音符存的选项，在 meta.json 里和 options 并列


def options_of(meta: dict) -> Options:
    """meta.json 里存着的编排选项"""
    options = Options(**meta.get("options", {}), title=meta.get("title", ""))
    for name in OVERRIDES:
        setattr(options, name, meta.get(name, getattr(options, name)))
    return options


def _use_detail(raw: dict, opts: Options | None) -> bool:
    return bool(opts and opts.detail and raw.get("detail"))


def raw_parts(raw: dict, opts: Options | None = None) -> dict[str, list[dict]]:
    """raw.json 里各声部的音符；opts.detail 时有细节版本的声部换成细节版本。"""
    parts = dict(raw["parts"])
    if _use_detail(raw, opts):
        parts.update(raw["detail"])
    return parts


def notes_version(raw: dict, opts: Options | None = None) -> str:
    """raw_parts 给的是哪一版音符。写进 analysis.json，前端看它变了才重取 /parts。歌词对齐换了音符也跟着变。"""
    v = "detail" if _use_detail(raw, opts) else "default"
    return f"{v}+lyrics:{raw['lyrics_version']}" if raw.get("lyrics_version") else v


BPM_RANGE = (20.0, 400.0)
# 指定 BPM 时拍网格能换的比例：一拍拆成几拍或几拍并成一拍。任意比例（比如实测 95、指定 100）
# 会每隔十几拍凭空多出或少掉一拍，小节越排越歪，所以只取最近的简单比例，谱上照写指定的数字
SIMPLE_RATIOS = (1 / 3, 1 / 2, 2 / 3, 3 / 4, 1.0, 4 / 3, 3 / 2, 2.0, 3.0)


def _rescale_beats(b: np.ndarray, factor: float) -> np.ndarray:
    """拍网格按速度比例重采样：2 是每拍一分为二，0.5 是两拍并一拍，1.5 是两拍里放三拍。
    新的拍点在原拍点之间插值，原来的速度起伏照样保留。"""
    if factor == 1 or len(b) < 2:
        return b
    pos = np.arange(0, (len(b) - 1) * factor + 1e-6) / factor
    return np.interp(pos, np.arange(len(b), dtype=float), b)


def _speed(detected: float, opts: Options) -> float:
    """拍网格要乘的速度倍数：指定了 BPM 就取它和实测速度 detected 之比最接近的简单比例（按倍数算远近），
    否则用 tempo_factor"""
    if not opts.bpm:
        return opts.tempo_factor
    if not BPM_RANGE[0] <= opts.bpm <= BPM_RANGE[1]:
        raise ValueError(f"速度要在 {BPM_RANGE[0]:.0f}–{BPM_RANGE[1]:.0f} BPM 之间")
    ratio = opts.bpm / detected
    return min(SIMPLE_RATIOS, key=lambda r: abs(np.log(ratio / r)))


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
    lyrics: dict[str, dict[int, str]]  # 单音声部量化后每个音挂的字：起始 tick → 字（score.line_lyrics）

    options: Options
    source_id: str
    detected_tempo: float = 0.0  # 实测速度（没按指定 BPM 或倍数改过的）

    @property
    def lead(self) -> PartSpec:
        return SOLO if self.source_id else MELODY

    @property
    def bar_times(self) -> list[float]:
        """每小节的起点（秒），最后多一个：曲子的结尾"""
        return [b.time for b in self.bars] + [self.raw["duration"]]

    def marks(self, part: str) -> dict[int, Note]:
        """单音声部每个音的奏法：起始 tick → 音符"""
        marks = score.line_marks(self.parts.get(part, []), self.lines[part], self.grid)
        if part == SOLO.id and self.options.link_overrides:
            for start, _, pitch in self.lines[part]:
                link = self.options.link_overrides.get(_note_id(self, start, pitch))
                if link is not None and start in marks:
                    marks[start] = replace(marks[start], link=link or None)
        return marks

    @cached_property
    def tracks(self) -> list[alphatex.Track]:
        return _score_tracks(self)

    @cached_property
    def tex(self) -> str | None:
        """alphaTex 乐谱。排指法要一点时间，analysis.json 和 score.alphatex 共用这一份。"""
        return alphatex.write(self.tracks, self.bars, self.grid.tempo, self.title, self.key)


def _beat_grid(raw: dict, opts: Options, chord_notes: list[Note]) -> tuple[BeatGrid, float]:
    """拍网格和实测速度。MIDI 自带准确的拍子和小节线；录音测出来的要整理、补齐头尾，再按和弦音找小节线。"""
    exact = "midi_tracks" in raw
    raw_beats = np.array(raw["raw_beats"])
    if not exact:
        raw_beats = beats.regularize(raw_beats)
    detected_tempo = beats.tempo_of(raw_beats)
    speed = _speed(detected_tempo, opts)
    raw_beats = _rescale_beats(raw_beats, speed)
    if exact:
        grid_beats = raw_beats if len(raw_beats) > 1 else beats.extend(raw_beats, raw["duration"])
        meter = opts.beats_per_bar or raw["meter"]
        starts = np.arange(0, len(grid_beats) - 1, meter)
        if not opts.beats_per_bar and speed == 1 and raw.get("bar_starts"):
            starts = np.array(raw["bar_starts"], dtype=int)
        return BeatGrid(grid_beats, meter, starts), detected_tempo
    grid_beats = beats.extend(raw_beats, raw["duration"])
    segs = np.stack([grid_beats[:-1], grid_beats[1:]], axis=1)
    beat_chroma = chords.notes_chroma(chord_notes, segs)
    return beats.build_grid(grid_beats, np.array(raw["raw_downbeats"]), opts.beats_per_bar, beat_chroma), detected_tempo


def compute(raw: dict, opts: Options | None = None) -> Arrangement:
    """编排：只算不写文件。"""
    opts = opts or Options()
    parts = {k: [Note(**n) for n in v] for k, v in raw_parts(raw, opts).items()}
    specs = source_specs(raw)
    source = opts.melody_source
    playable = [p.id for p in specs if not p.drums and parts.get(p.id)]
    if not source and not any(p.role == MELODY.role for p in specs):  # 没有现成的旋律声部，从别的声部里提
        source = next(iter(playable), "")
    if source.isdecimal() and 1 <= int(source) <= len(playable):
        source = playable[int(source) - 1]
    if source:
        if opts.melody_mode not in {"smooth", "highest"}:
            raise ValueError("未知的旋律提取方式")
        if source not in playable:
            raise ValueError("所选声部没有可用音符")
        if not 5 <= opts.max_fret <= tab.MAX_FRET or not -2 <= opts.octave <= 2:
            raise ValueError("品位或八度超出范围")
        parts[SOLO.id] = extract(parts[source], opts.melody_mode, opts.octave, opts.max_fret)
        if contour := raw.get("contours", {}).get(source):
            parts[SOLO.id] = articulation.annotate(parts[SOLO.id], contour, bends=True)
    melody, bass = parts.get(SOLO.id if source else MELODY.id, []), parts.get(BASS.id, [])
    harmony = [n for p in specs if p.harmony for n in parts.get(p.id, [])]
    chord_notes = [replace(n, velocity=max(1, round(n.velocity * p.chord_weight)))
                   for p in specs if p.chord_weight for n in parts.get(p.id, [])]

    grid, detected_tempo = _beat_grid(raw, opts, chord_notes + bass)
    if opts.bar_shift:
        grid = replace(grid, bar_starts=_shift_bars(grid.bar_starts, opts.bar_shift, grid.beats_per_bar, len(grid.beats)))
    grid = replace(grid, nominal_tempo=opts.bpm)

    chord_list = chords.recognize(grid, chord_notes, bass)
    if opts.key_override:
        k = _parse_key(opts.key_override)
    else:
        k = key.estimate(melody, bass, harmony, downbeat_times=grid.beats[grid.bar_starts])
        k = _refine_mode_with_chords(k, chord_list)

    bars = score.make_bars(grid)
    lines, triplets, line_lyrics = {}, {}, {}
    for p in (*PARTS, SOLO):
        if not p.mono or (p is SOLO and not source):
            continue
        notes = parts.get(p.id, [])
        lines[p.id], triplets[p.id] = score.quantize_line(notes, grid)
        line_lyrics[p.id] = score.line_lyrics(notes, lines[p.id], grid)
        score.layout_part(bars, p.id, lines[p.id], triplets[p.id])
    score.layout_chords(bars, score.quantize_chords(chord_list, grid))
    bars = score.drop_empty_pickup(bars)

    title = opts.title or Path(raw["source"]).stem
    return Arrangement(raw, title, grid, k, chord_list, bars, parts, lines, triplets, notes_version(raw, opts), line_lyrics, opts, source, detected_tempo)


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
    if arr.raw.get("midi_hash") and not arr.raw.get("midi_edited"):
        original = Path(arr.raw["source"])
        if original.is_file():
            data = original.read_bytes()
            if hashlib.sha256(data).hexdigest() == arr.raw["midi_hash"]:
                path.write_bytes(data)
                return
    export.write_midi(path, arr.grid, [p for p in source_specs(arr.raw) if p.id in arr.parts], arr.parts)


def _write_melody_mid(arr: Arrangement, path: Path) -> None:
    export.write_midi(path, arr.grid, [arr.lead], arr.parts, quantized={arr.lead.id: arr.lines[arr.lead.id]})


def _write_musicxml(arr: Arrangement, path: Path) -> None:
    export.write_musicxml(path, arr.bars, arr.key, arr.grid.tempo, arr.title, [arr.lead], arr.marks(arr.lead.id))


def _write_alphatex(arr: Arrangement, path: Path) -> None:
    if arr.tex:
        path.write_text(arr.tex, encoding="utf-8")
    else:
        path.unlink(missing_ok=True)


def _write_jianpu(arr: Arrangement, path: Path) -> None:
    path.write_text(export.jianpu_text(arr.bars, arr.key, arr.lead.id, arr.grid.tempo, arr.title), encoding="utf-8")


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


def _note_id(arr: Arrangement, start: int, pitch: int) -> str:
    return f"{arr.source_id}:{round(float(arr.grid.beat_time(start / score.TPB)) * 1000)}:{pitch}"


def _position_id(arr: Arrangement, event: tab.TabEvent) -> str:
    return _note_id(arr, event.start, event.pitches[0])


def _positions(event: tab.TabEvent, limit: int) -> dict[int, int]:
    pitch = event.fretted[0]
    return {
        string: pitch - base
        for string, base in enumerate(tab.GUITAR, 1)
        if 0 <= pitch - base <= limit
    }


def _score_tracks(arr: Arrangement) -> list[alphatex.Track]:
    """单音声部用简谱同一份量化结果（连三连音的拍一起）；人声也排吉他指法，可以当吉他谱弹。"""
    out = []
    specs = source_specs(arr.raw)
    if arr.source_id:
        specs = (SOLO, *specs)
    for p in specs:
        if p.drums:
            continue
        if p.mono:
            events = tab.line_events(arr.lines[p.id], p.tuning, arr.marks(p.id))
        else:
            events = tab.quantize(arr.parts.get(p.id, []), arr.grid, p.tuning)
            # 吉他这类多音弦乐器：精简成读得了的谱（重复的和弦合并、按住的音写成连音、减音）
            if p.tuning:
                events = tab.simplify(events)
        if p is SOLO:
            opts = arr.options
            # Keep incompatible pins dormant until the original fret limit returns.
            bent = {b.start for a, b in pairwise(events) if a.link == "bend"}  # 弦跟着推之前的那个音
            fixed = {
                e.start: string for e in events
                if e.start not in bent
                and (string := opts.string_overrides.get(_position_id(arr, e))) is not None
                and string in _positions(e, opts.max_fret)
            }
            tab.assign_fingering(events, tab.GUITAR, max_fret=opts.max_fret,
                                  fixed_strings=fixed,
                                  shift_weight=2 if opts.fewer_shifts else 0.35,
                                  skip_weight=0.8 if opts.fewer_skips else 0)
        elif p.tuning:
            tab.assign_fingering(events, p.tuning, hold=not p.mono)
        out.append(alphatex.Track(p.id, p.label, events, p.program, p.tuning, p.clef, arr.triplets.get(p.id, frozenset()),
                                  arr.lyrics.get(p.id, {})))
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
        "midi_input": "midi_tracks" in raw,
        "solo_source": arr.source_id,
        "solo_count": len(arr.lines.get(SOLO.id, [])),
        "stems": raw.get("stems", ["vocals", "drums", "bass", "other"]),
        "duration": raw["duration"],
        "tuning": raw["tuning"],
        "key": k.to_dict(),
        "tempo": grid.tempo,
        "detected_tempo": arr.detected_tempo,
        "grid": grid.to_dict(),
        "ticks_per_beat": score.TPB,
        "notes_version": arr.notes_version,
        # 有没有「保留经过音」的版本可选：旧任务没有，手改过的声部也不再用
        "detail_available": bool(raw.get("detail")),
        "has_lyrics": bool(raw.get("lyrics_version")),
        "chords": [c.to_dict() | {"symbol": chord_symbol(c, k), "degree": chord_degree(c, k)} for c in arr.chords],
        "bars": bar_json,
    }
    if arr.tex:
        result["alphatex"] = arr.tex
    if arr.source_id:
        positions = []
        for event in arr.tracks[0].events:
            key = _position_id(arr, event)
            string, fret = event.fingering[0]
            positions.append({
                "id": key, "tick": event.start, "end": event.end, "pitch": event.pitches[0],
                "string": string, "fret": fret, "choices": _positions(event, arr.options.max_fret),
                "fixed": arr.options.string_overrides.get(key) == string,
            })
        result["positions"] = positions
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
    return {**raw, "parts": {**raw["parts"], **edits}, "detail": detail, "midi_edited": True}


def stored_raw(out_dir: str | Path) -> dict:
    """raw.json 原样，不套手改、歌词和奏法。要改 raw.json 再写回去时用它，别的地方用 load_raw"""
    return json.loads((Path(out_dir) / "raw.json").read_text(encoding="utf-8"))


def load_raw(out_dir: str | Path, edits: bool = True) -> dict:
    """读 raw.json；edits 时手改的声部换进去；有对齐好的歌词时修正旋律、挂上字（见 with_lyrics）；
    最后给旋律标奏法（见 with_articulation）。读转写结果都走这里"""
    ed = read_edits(out_dir) if edits else {}
    raw = with_articulation(with_lyrics(with_edits(stored_raw(out_dir), ed), out_dir, set(ed)), out_dir)
    # 主音吉他的奏法在 compute 里标，那时才知道是哪些音
    return {**raw, "contours": {"guitar": articulation.Contour.load(Path(out_dir) / lead.CONTOUR)}}


def _mono(notes: list[dict]) -> list[dict]:
    """排序、去掉空音，重叠的前一个截到后一个起点：旋律必须是单音"""
    notes = sorted((n for n in notes if n["offset"] > n["onset"]), key=lambda n: n["onset"])
    for a, b in pairwise(notes):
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
    if notes is not None and next(p for p in source_specs(raw) if p.id == part).mono:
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
    return load_raw(out_dir)  # 手改的旋律要重新挂字


# ---------------------------------------------------------------- 歌词

LYRICS = "lyrics.txt"  # 用户给的歌词（纯文本或 LRC），原样存
LYRICS_ALIGN = "lyrics_align.json"  # 对齐结果：{"sha": 歌词和主唱分轨的指纹, "syllables": [...]}
LEAD_F0 = "lead_f0.npz"  # 主唱分轨的 CREPE 音高，修正时切开的音按它重估音高
LYRIC_FIX = lyrics.FixParams()  # 修正参数，见 lyrics.FixParams 的默认值


def read_lyrics(out_dir: str | Path) -> str:
    p = Path(out_dir) / LYRICS
    return p.read_text(encoding="utf-8") if p.exists() else ""


def save_lyrics(out_dir: str | Path, text: str) -> None:
    """存歌词（空的就删掉）。对齐结果靠指纹判断是否过期，不用在这里删。"""
    p = Path(out_dir) / LYRICS
    if text.strip():
        p.write_text(text, encoding="utf-8")
    else:
        p.unlink(missing_ok=True)


def _lead(out_dir: Path) -> Path:
    return out_dir / "stems" / "lead.wav"


def _lyrics_sha(out_dir: Path, text: str) -> str:
    lead = _lead(out_dir)
    stamp = f"{lead.stat().st_size}:{lead.stat().st_mtime_ns}" if lead.exists() else ""
    return hashlib.sha1(f"{text}\0{stamp}".encode()).hexdigest()[:12]


def read_alignment(out_dir: str | Path) -> list[lyrics.Syllable] | None:
    """和当前歌词、当前主唱分轨对得上的对齐结果；没有或过期时 None。"""
    out = Path(out_dir)
    p = out / LYRICS_ALIGN
    text = read_lyrics(out)
    if not text.strip() or not p.exists():
        return None
    data = json.loads(p.read_text(encoding="utf-8"))
    if data.get("sha") != _lyrics_sha(out, text):
        return None
    return [lyrics.Syllable(**s) for s in data["syllables"]]


def align_lyrics(out_dir: str | Path, progress: Progress = _noop) -> list[lyrics.Syllable]:
    """把歌词对齐到主唱分轨（慢：MMS_FA 和 CREPE 各跑一遍主唱），结果缓存在任务目录。"""
    out = Path(out_dir)
    text = read_lyrics(out)
    units = lyrics.parse(text)
    if not units:
        raise ValueError("歌词里没有能对齐的字")
    progress("读取主唱", 0.1)
    y, sr = audio.load(_lead(out), sr=44100, mono=True)
    y = y[0]
    if not (out / LEAD_F0).exists():
        progress("主唱音高", 0.3)
        save_contour(out, y, sr)
    progress("对齐歌词", 0.6)
    syl = lyrics.align(y, sr, units)
    data = {"sha": _lyrics_sha(out, text), "syllables": [s.__dict__ for s in syl]}
    (out / LYRICS_ALIGN).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    progress("完成", 1.0)
    return syl


def save_contour(out_dir: str | Path, y: np.ndarray, sr: int,
                 f0: tuple[np.ndarray, np.ndarray] | None = None, onset: np.ndarray | None = None) -> None:
    """主唱分轨（单声道）的逐帧音高、起音强度、音量，存在任务目录：歌词修正和认奏法都要用，CREPE 只跑一遍。
    转写时已经算过的 f0、onset 传进来，没有才算。"""
    midi, conf = melody.pitch_track(y, sr) if f0 is None else f0
    onset = vocal.onset_envelope(y, sr) if onset is None else onset
    articulation.Contour(midi, conf, onset, melody.loudness(y, sr)).save(Path(out_dir) / LEAD_F0)


def with_articulation(raw: dict, out_dir: str | Path) -> dict:
    """旋律声部标上连奏、滑音、颤音（articulation.annotate）。没存过主唱曲线的旧任务原样返回。"""
    m = MELODY.id
    if not raw["parts"].get(m):
        return raw
    contour = articulation.Contour.load(Path(out_dir) / LEAD_F0, raw.get("tuning", 0.0))
    if contour is None:
        return raw

    def mark(notes: list[dict]) -> list[dict]:
        return [n.to_dict() for n in articulation.annotate([Note(**n) for n in notes], contour)]

    detail = {k: mark(v) if k == m else v for k, v in (raw.get("detail") or {}).items()}
    return {**raw, "parts": {**raw["parts"], m: mark(raw["parts"][m])}, "detail": detail}


def _lead_f0(out_dir: Path, tuning: float) -> tuple[np.ndarray, np.ndarray] | None:
    p = out_dir / LEAD_F0
    if not p.exists():
        return None
    f = np.load(p)
    return f["midi"].astype(float) - tuning, f["conf"].astype(float)


def with_lyrics(raw: dict, out_dir: str | Path, edited: set[str]) -> dict:
    """有对齐好的歌词时：旋律声部（含细节版本）按字边界修正并挂上字（lyrics.fix_notes）；
    手改过的旋律不再修正，只挂字，用户改的音符原样保留。"""
    out = Path(out_dir)
    syl = read_alignment(out)
    if not syl:
        return raw
    f0 = _lead_f0(out, raw.get("tuning", 0.0))

    def fix(notes: list[dict], attach_only: bool) -> list[dict]:
        ns = [Note(**n) for n in notes]
        if attach_only:
            labels = lyrics.attach(ns, syl, LYRIC_FIX)
        else:
            ns, labels = lyrics.fix_notes(ns, syl, f0, LYRIC_FIX)
        for n, lab in zip(ns, labels):
            n.lyric = lab
        return [n.to_dict() for n in ns]

    m = MELODY.id
    parts = dict(raw["parts"])
    if m in parts:
        parts[m] = fix(parts[m], m in edited)
    detail = dict(raw.get("detail") or {})
    if m in detail:
        detail[m] = fix(detail[m], False)
    version = json.loads((out / LYRICS_ALIGN).read_text(encoding="utf-8"))["sha"]
    return {**raw, "parts": parts, "detail": detail, "lyrics_version": version}


def load_or_transcribe(src: str | Path, out_dir: str | Path, progress: Progress = _noop) -> dict:
    """有当前版本的 raw.json 就直接用，否则重跑模型。手改的声部换进去。"""
    out = Path(out_dir)
    midi = Path(src).suffix.lower() in {".mid", ".midi"}
    if (out / "raw.json").exists():
        raw = load_raw(out)
        digest = hashlib.sha256(Path(src).read_bytes()).hexdigest() if midi else None
        if raw.get("version") == RAW_VERSION and raw.get("midi_hash") == digest:
            return raw
    if midi:
        progress("读取 MIDI", 0.5)
        out.mkdir(exist_ok=True, parents=True)
        (out / "raw.json").write_text(json.dumps(read_midi(Path(src).resolve(), RAW_VERSION)), encoding="utf-8")
    else:
        transcribe(src, out, progress)
    return load_raw(out)


def run(src: str | Path, out_dir: str | Path, opts: Options | None = None, progress: Progress = _noop) -> dict:
    out = Path(out_dir)
    raw = load_or_transcribe(src, out, progress)
    progress("编排导出", 0.97)
    result = arrange(raw, out, opts)
    progress("完成", 1.0)
    return result
