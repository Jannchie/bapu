"""主唱旋律转写：分轨后的主唱（lead）单声道音频 → 音符。

METHODS 里每种方法签名相同，scripts/eval_vocal.py 用它们在 MIR-ST500 上对比。
扒谱流程用 transcribe_both()：YourMT3+（MIR-ST500 上最好），环境没建好时退回 SOME。
"""

import hashlib
import json
import logging
import subprocess
import tempfile
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path
from typing import Callable

import librosa
import numpy as np

from . import audio, melody, poly
from .device import DEVICE
from .lyrics import body_pitch
from .notes import Note

RANGE = (40, 88)  # 人声音域（MIDI）
ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "tools"
RUNNERS = ROOT / "scripts/vocal_runners"
log = logging.getLogger(__name__)


def basic_pitch(y: np.ndarray, sr: int) -> tuple[list[Note], float]:
    """basic-pitch 多音转写 → 去残留 → 单音化 → CREPE 复核半音与八度。返回 (音符, 整体音准偏移)。"""
    lo, hi = RANGE
    notes = poly.to_notes(poly.infer(y, sr), min_pitch=lo, max_pitch=hi, onset_thresh=0.5, frame_thresh=0.3)
    notes = poly.monophonize(poly.drop_bleed(notes, y, sr))
    if not notes:
        return notes, 0.0
    return _refine_vocal_pitch(notes, y, sr)


def _refine_vocal_pitch(notes: list[Note], y: np.ndarray, sr: int) -> tuple[list[Note], float]:
    """人声音高用 CREPE 复核：颤音、滑音多，basic-pitch 偶尔差半音。"""
    midi, conf = melody.pitch_track(y, sr, fmin=70, fmax=1200)
    voiced = conf > 0.5
    tuning = melody.estimate_tuning(midi, voiced)
    midi = midi - tuning
    frame = melody.FRAME
    for n in notes:
        a, b = int(n.onset / frame), int(n.offset / frame)
        # 只看音符中段，避开起音滑音
        a2, b2 = a + (b - a) // 4, b - (b - a) // 4
        seg = midi[a2:b2][voiced[a2:b2]]
        if len(seg) >= 3:
            p = int(np.round(np.median(seg)))
            if abs(p - n.pitch) == 1 or (abs(p - n.pitch) == 12 and np.mean(voiced[a2:b2]) > 0.8):
                n.pitch = p
    return notes, tuning


def tool_python(tool: str) -> Path:
    """tools/<tool> 自己环境里的 python"""
    python = TOOLS / tool / ".venv/Scripts/python.exe"
    return python if python.exists() else TOOLS / tool / ".venv/bin/python"


def _external(tool: str, runner: str, y: np.ndarray, sr: int) -> list:
    """在 tools/<tool>/.venv 里跑 scripts/vocal_runners/<runner>，返回它写的 JSON（格式见各 runner）。

    依赖和 bapu 冲突的模型（ROSVOT 要 python 3.9，YourMT3 要 transformers 4.39）单独建环境、靠子进程隔离。
    """
    with tempfile.TemporaryDirectory() as d:
        wav, out, jobs = Path(d) / "in.wav", Path(d) / "out.json", Path(d) / "jobs.json"
        audio.save(wav, y, sr)
        jobs.write_text(json.dumps([[str(wav), str(out)]]), encoding="utf-8")
        subprocess.run([str(tool_python(tool)), str(RUNNERS / runner), str(jobs)], check=True, capture_output=True)
        return json.loads(out.read_text(encoding="utf-8"))


def _tuning(raw: list[list[float]]) -> float:
    p = np.array([n[2] for n in raw])
    return melody.estimate_tuning(p, np.ones(len(p), bool))


def _round_notes(raw: list[list[float]]) -> list[Note]:
    """已减去音准偏移的浮点音符 → 取整，去掉音域外和太短的音。"""
    lo, hi = RANGE
    notes = [Note(a, b, int(round(q))) for a, b, q in raw]
    return [n for n in notes if lo <= n.pitch <= hi and n.duration > 0.03]


def _from_float_notes(raw: list[list[float]]) -> tuple[list[Note], float]:
    """浮点音高的音符 → 估整体音准偏移后取整，去掉音域外的音。"""
    if not raw:
        return [], 0.0
    tuning = _tuning(raw)
    return _round_notes([[a, b, q - tuning] for a, b, q in raw]), tuning


def onset_envelope(y: np.ndarray, sr: int) -> np.ndarray:
    """逐帧（melody.FRAME）起音强度（spectral flux），按全曲 95 分位归一化。"""
    env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=int(sr * melody.FRAME))
    return env / (np.percentile(env, 95) + 1e-9)


@dataclass
class RefineParams:
    """默认值是 MIR-ST500 上两折交叉验证选出的（两折结果相同）。"""

    merge_gap: float = 0.03  # 前后两段间隔小于这么多秒才考虑合并
    same_onset: float = 0.6  # 同音高的两段：交界处起音强度低于它就合并（没有重新起音）
    step_onset: float = 1.0  # 差 1–2 个半音的两段：同上
    max_frag: float = 0.25  # 差 1–2 个半音时，较短的一段短于这么多秒才合并（滑音、颤音碎片）
    # 以下几项要 CREPE 音高（refine 的 f0 参数），默认关
    # keep_stable、hold：两段都符合其中一条就是唱出来的音，不当碎片合并
    keep_stable: float | None = None  # 一半以上的有声帧在自己音高这么多半音以内
    stable_min: float = 0.0  # keep_stable 只认至少这么多秒的段
    hold: float | None = None  # CREPE 音高有这么多秒的平台（见 _plateaus）落在自己的半音上
    split: float | None = None  # SOME 音高离半音格超过这么多、里面有两个不同半音的平台（各至少 hold 秒）的段：切成两个音
    snap: float | None = None  # SOME 音高离半音格超过这么多（滑音被平均到两个半音之间）时，改用 CREPE 主体音高
    correct: float | None = None  # 合并前逐段：CREPE 主体稳稳落在另一个半音上（离半音格不到这么多）时信 CREPE


# 保留快速经过音：MIR-ST500 的标注习惯把快速经过音、装饰音并进一个长音，默认参数照它调，
# 快歌里八分音符长的经过音也会被并掉。COnPOff/COnP/COn 0.322/0.580/0.652 → 0.300/0.536/0.643，但更接近实际唱的音。
# 主要看平台（hold）：带滑音的经过音只有一小半时间停在音高上，SOME 的边界又常比实际换音晚几十毫秒，
# 按“一半帧在格上”（keep_stable）认不出来（71→69→67 并成一个 69）。keep_stable 留给音高有起伏、凑不出平台的音，
# 只认 0.2 秒以上的段：更短的碎片也常有一半帧在格上，全保下来 COnP 掉到 0.524
DETAIL = RefineParams(keep_stable=0.3, stable_min=0.2, hold=0.1, split=0.3, snap=0.3, correct=0.25)
PLATEAU_WIDTH = 0.45  # 平台内 CREPE 音高的起伏上限（半音）
PLATEAU_LEAD = 0.1  # 平台可以比 SOME 的段起点早这么多秒：音高常在换字之前就滑到下一个音


def _frames(f0: tuple[np.ndarray, np.ndarray], a: float, b: float) -> tuple[np.ndarray, float]:
    """[a, b) 里有声帧的 CREPE 音高，和有声帧的比例。"""
    midi, conf = f0
    i0, i1 = int(a / melody.FRAME), max(int(b / melody.FRAME), int(a / melody.FRAME) + 1)
    voiced = conf[i0:i1] > 0.5
    return midi[i0:i1][voiced], float(voiced.mean()) if len(voiced) else 0.0


def _plateaus(f0: tuple[np.ndarray, np.ndarray], hold: float) -> np.ndarray:
    """CREPE 音高的平台 [[起始帧, 结束帧), ...]：其中任意连续 hold 秒都有声、起伏不超过 PLATEAU_WIDTH。

    滑音、颤音一直在动，凑不出这样的一段；跳进（中间没有滑音）也会把前后两个平台断开。
    """
    midi, conf = f0
    h = int(round(hold / melody.FRAME))
    if len(midi) < h:
        return np.zeros((0, 2), int)
    w = np.lib.stride_tricks.sliding_window_view(midi, h)
    flat = (w.max(1) - w.min(1) <= PLATEAU_WIDTH) & (np.lib.stride_tricks.sliding_window_view(conf, h).min(1) > 0.5)
    edge = np.diff(np.concatenate([[0], flat.astype(int), [0]]))
    return np.stack([np.flatnonzero(edge == 1), np.flatnonzero(edge == -1) + h - 1], 1)


def _confident_pitch(f0: tuple[np.ndarray, np.ndarray], a: float, b: float, tol: float) -> int | None:
    """CREPE 在这段的主体（中间 60%）有声、平稳、落在半音格上时给出那个半音，否则 None。"""
    d = b - a
    m, vf = _frames(f0, a + 0.2 * d, b - 0.2 * d)
    if len(m) < 5 or vf < 0.7:
        return None
    q25, med, q75 = np.percentile(m, [25, 50, 75])
    if q75 - q25 > 0.6 or abs(med - round(med)) > tol:
        return None
    return int(round(med))


@dataclass
class _Crepe:
    """refine 里用的 CREPE 数据：减去整体音准偏移后的 (音高, 置信度)，和 hold 打开时的平台。"""

    f0: tuple[np.ndarray, np.ndarray]
    hold: float | None
    plateaus: np.ndarray | None

    @classmethod
    def build(cls, f0: tuple[np.ndarray, np.ndarray], tuning: float, hold: float | None) -> "_Crepe":
        f0 = (f0[0] - tuning, f0[1])
        return cls(f0, hold, _plateaus(f0, hold) if hold is not None else None)

    def levels(self, a: float, b: float) -> list[tuple[float, float, float]]:
        """[a, b) 里至少 hold 秒的平台：(起, 止, 音高中位数)。只在 hold 打开时调。"""
        assert self.plateaus is not None and self.hold is not None
        i0, i1 = int(round(a / melody.FRAME)), int(round(b / melody.FRAME))
        k0 = np.searchsorted(self.plateaus[:, 1], i0, side="right")
        k1 = np.searchsorted(self.plateaus[:, 0], i1, side="left")
        out = []
        for s, e in self.plateaus[k0:k1].tolist():
            s, e = max(s, i0), min(e, i1)
            if (e - s) * melody.FRAME >= self.hold - 1e-6:
                out.append((s * melody.FRAME, e * melody.FRAME, float(np.median(self.f0[0][s:e]))))
        return out

    def stable(self, n: list[float], params: RefineParams) -> bool:
        """这段是唱稳了的音（不是滑音、颤音碎片）。"""
        # 有一段平台落在自己的半音上（后面接着滑向下一个音也算）
        if self.plateaus is not None and any(round(p) == round(n[2]) for _, _, p in self.levels(n[0] - PLATEAU_LEAD, n[1])):
            return True
        # 一半以上的有声帧在自己的音高上（前后带点滑音也算）
        if params.keep_stable is None or n[1] - n[0] < params.stable_min:
            return False
        m, vf = _frames(self.f0, n[0], n[1])
        return bool(len(m) >= 5 and vf > 0.6 and np.mean(np.abs(m - round(n[2])) < params.keep_stable) >= 0.5)


def _split(notes: list[list[float]], crepe: _Crepe, tol: float) -> list[list[float]]:
    """SOME 音高离半音格超过 tol、里面有两个以上不同半音平台的段：在平台之间切开，各取平台的半音。"""
    pieces: list[list[float]] = []
    for n in notes:
        seq: list[tuple[float, float, float]] = []  # 这段里的平台，相邻同半音的并成一个
        if abs(n[2] - round(n[2])) > tol:
            for r in crepe.levels(n[0], n[1]):
                if seq and round(seq[-1][2]) == round(r[2]):
                    seq[-1] = (seq[-1][0], r[1], seq[-1][2])
                else:
                    seq.append(r)
        if len(seq) < 2:
            pieces.append(n)
            continue
        # 在前后两个平台之间（换音处）切开
        cuts = [n[0], *((r[1] + nxt[0]) / 2 for r, nxt in zip(seq, seq[1:])), n[1]]
        pieces += [[a, b, float(round(r[2]))] for a, b, r in zip(cuts, cuts[1:], seq)]
    return pieces


def _correct(notes: list[list[float]], crepe: _Crepe, tol: float) -> None:
    """CREPE 主体稳稳落在另一个半音上（差 1–2 个半音）的段，改信 CREPE。原地改。"""
    for n in notes:
        p = _confident_pitch(crepe.f0, n[0], n[1], tol)
        if p is not None and 0 < abs(p - round(n[2])) <= 2:
            n[2] = float(p)


def _merge(notes: list[list[float]], onset: np.ndarray, params: RefineParams, crepe: _Crepe | None) -> list[list[float]]:
    """合并碎片：同音高没有重新起音的；差 1–2 个半音、较短一段很短、没重新起音、又不是两段都唱稳的。"""

    def boundary_onset(t: float) -> float:
        k = int(t / melody.FRAME)
        return float(onset[max(0, k - 2): k + 3].max()) if k < len(onset) else 0.0

    changed = True
    while changed:
        changed = False
        out: list[list[float]] = []
        for cur in notes:
            if out:
                prev = out[-1]
                gap = cur[0] - prev[1]
                step = abs(round(cur[2]) - round(prev[2]))
                strength = boundary_onset(cur[0])
                short = min(prev[1] - prev[0], cur[1] - cur[0])
                merge = gap < params.merge_gap and (
                    (step == 0 and strength < params.same_onset)
                    or (step in (1, 2) and short < params.max_frag and strength < params.step_onset
                        and not (crepe is not None and crepe.stable(prev, params) and crepe.stable(cur, params)))
                )
                if merge:
                    # 合并后的音高取较长那段的
                    if cur[1] - cur[0] > prev[1] - prev[0]:
                        prev[2] = cur[2]
                    prev[1] = cur[1]
                    changed = True
                    continue
            out.append(list(cur))
        notes = out
    return notes


def _snap(notes: list[list[float]], crepe: _Crepe, tol: float) -> None:
    """SOME 音高离半音格超过 tol（滑音被平均到两个半音之间）的，改用 CREPE 主体音高。原地改。"""
    for n in notes:
        if abs(n[2] - round(n[2])) > tol:
            p = body_pitch(crepe.f0, n[0], n[1])
            if p is not None and abs(p - n[2]) < 1.5:
                n[2] = p


def refine(
    raw: list[list[float]], onset: np.ndarray, params: RefineParams | None = None,
    f0: tuple[np.ndarray, np.ndarray] | None = None,
) -> tuple[list[Note], float]:
    """SOME 输出的后处理：合并被滑音、颤音切开的碎片。onset 是 onset_envelope 的结果。

    MIR-ST500 上 SOME 多出 28% 的音符，其中 80% 落在某个标注音符内部（一个长音被切成几段）。
    用 CREPE 音高整体替换 SOME 的音高试过，反而变差（COnP 0.505 → 0.494）；
    把 SOME 的边界挪到 CREPE 的换音处也变差（COn 0.652 → 0.617，SOME 的边界更接近标注的换字位置）。
    f0 是 melody.pitch_track 的 (音高, 置信度)，只在 RefineParams 里要 CREPE 的几项打开时用。
    """
    params = params or RefineParams()
    if not raw:
        return [], 0.0
    tuning = _tuning(raw)
    notes = [[a, b, q - tuning] for a, b, q in raw]  # [onset, offset, 浮点音高]
    crepe = _Crepe.build(f0, tuning, params.hold) if f0 is not None else None
    if crepe is not None and crepe.plateaus is not None and params.split is not None:
        notes = _split(notes, crepe, params.split)
    if crepe is not None and params.correct is not None:
        _correct(notes, crepe, params.correct)
    notes = _merge(notes, onset, params, crepe)
    if crepe is not None and params.snap is not None:
        _snap(notes, crepe, params.snap)
    return _round_notes(notes), tuning


def some(y: np.ndarray, sr: int) -> tuple[list[Note], float]:
    """SOME（openvpi，Singing-Oriented MIDI Extractor）：从 mel 频谱直接出音符边界和音高。

    再用 refine() 合并过度切分的碎片（同音高无重新起音、滑音/颤音碎片）。
    MIR-ST500 测试集 16 首上 COnP：basic-pitch 0.334，SOME 原始 0.505，加后处理 0.58
    （两折交叉验证的留出分数，两折选出的参数相同，即 RefineParams 默认值）。
    不做起音平移：在 MIR-ST500 上各方法的最佳平移量逐首高度相关（YouTube 音频与标注本身有错位），
    测不出纯粹的模型延迟；几十毫秒的偏差在量化到节拍网格时会被吸收。
    """
    return refine(*_some_raw(y, sr))


def some_detail(y: np.ndarray, sr: int) -> tuple[list[Note], float]:
    """SOME + 保留快速经过音的后处理（DETAIL）。MIR-ST500 COnP 0.536。"""
    return _detail(*_some_raw(y, sr), y, sr)


@dataclass
class Both:
    """模型只跑一次的两种后处理，和途中算出来的主唱曲线（后面认奏法还要用）。"""

    notes: list[Note]
    tuning: float  # 音准偏移
    detail: list[Note]  # 保留快速经过音的音符
    f0: tuple[np.ndarray, np.ndarray]  # melody.pitch_track
    onset: np.ndarray  # onset_envelope


def some_both(y: np.ndarray, sr: int) -> Both:
    """SOME 只跑一次。"""
    raw, onset = _some_raw(y, sr)
    notes, tuning = refine(raw, onset)
    f0 = melody.pitch_track(y, sr)
    return Both(notes, tuning, refine(raw, onset, DETAIL, f0)[0], f0, onset)


def _detail(raw: list[list[float]], onset: np.ndarray, y: np.ndarray, sr: int) -> tuple[list[Note], float]:
    return refine(raw, onset, DETAIL, melody.pitch_track(y, sr))


def _some_raw(y: np.ndarray, sr: int) -> tuple[list[list[float]], np.ndarray]:
    """SOME 的原始输出 [[onset, offset, 浮点音高], ...] 和 onset_envelope。"""
    from .third_party import some as some_model

    model = some_model.load(DEVICE)
    onset = onset_envelope(y, sr)
    if sr != model.sr:
        y = librosa.resample(y, orig_sr=sr, target_sr=model.sr)
    return [list(n) for n in model.transcribe(y)], onset


def rosvot(y: np.ndarray, sr: int) -> tuple[list[Note], float]:
    """ROSVOT（ACL 2024）：RMVPE 音高 + 音符边界模型，针对带噪 / 分离出的人声训练。

    只用于评测对比（MIR-ST500 上 COnP 0.36，不如 SOME）。需要先按 tools/ROSVOT 的说明建好 .venv。
    """
    return _from_float_notes(_external("ROSVOT", "rosvot_infer.py", y, sr))


def vote(passes: list[list[list[float]]], need: int = 2, tol: float = 0.06) -> list[list[float]]:
    """同一段人声转写几遍的结果合并成一份单音旋律。

    同音高、起音差不到 tol 秒的算同一个音，时间取中位数。票多的先放；不够 need 票的只用来补空，
    不和已放下的音重叠才留：整句只有一遍认出来时，也比漏掉好。
    """
    groups: list[list[tuple[float, float, float, int]]] = []
    for note in sorted((a, b, p, k) for k, notes in enumerate(passes) for a, b, p in notes):
        for g in reversed(groups[-12:]):
            if g[0][2] == note[2] and note[3] not in {n[3] for n in g} and abs(note[0] - np.mean([n[0] for n in g])) <= tol:
                g.append(note)
                break
        else:
            groups.append([note])
    merged = [(float(np.median([n[0] for n in g])), float(np.median([n[1] for n in g])), g[0][2], len(g)) for g in groups]
    out: list[list[float]] = []
    for a, b, p, votes in sorted(merged, key=lambda n: (-n[3], n[0])):
        limit = 0.6 if votes >= need else 0.3  # 和已有的音重叠超过较短者的这个比例就不要
        if all(abs(a - x) >= 0.05 and min(b, y) - max(a, x) <= limit * min(b - a, y - x) for x, y, _ in out):
            out.append([a, b, p])
    out.sort()
    for cur, nxt in zip(out, out[1:]):
        cur[1] = min(cur[1], nxt[0])
    return out


@cache
def _yourmt3_raw_cached(key: str, y: bytes, sr: int) -> list[list[float]]:
    return vote(_external("YourMT3", "yourmt3_infer.py", np.frombuffer(y, dtype=np.float32), sr))


def _yourmt3_raw(y: np.ndarray, sr: int) -> list[list[float]]:
    """YourMT3+ 的歌声音符。评测里同一段音频要试几种后处理，按内容缓存，模型只跑一次。"""
    b = np.ascontiguousarray(y, dtype=np.float32).tobytes()
    return [list(n) for n in _yourmt3_raw_cached(hashlib.sha1(b).hexdigest(), b, sr)]


def yourmt3(y: np.ndarray, sr: int) -> tuple[list[Note], float]:
    """YourMT3+（MLSP 2024，多乐器转写，YPTF.MoE+Multi）只取歌声：音高是整数，不做后处理。

    错开起点跑四遍再投票（见 vote），MIR-ST500 测试集 16 首 COnP 0.708（只跑一遍 0.683，SOME 0.580）。
    需要先按 README 建好 tools/YourMT3/.venv。
    """
    return _round_notes(_yourmt3_raw(y, sr)), 0.0


def yourmt3_refine(y: np.ndarray, sr: int) -> tuple[list[Note], float]:
    """YourMT3+ 加 refine 的默认后处理（合并碎片）。"""
    return refine(_yourmt3_raw(y, sr), onset_envelope(y, sr))


def yourmt3_detail(y: np.ndarray, sr: int) -> tuple[list[Note], float]:
    """YourMT3+ 加 DETAIL 后处理（CREPE 切分、校正音高）。"""
    return _detail(_yourmt3_raw(y, sr), onset_envelope(y, sr), y, sr)


def yourmt3_both(y: np.ndarray, sr: int) -> Both:
    """YourMT3+ 只跑一次。

    YourMT3 的音高是整数，测不出音准偏移，改从 DETAIL 本来就要跑的 CREPE 音高估。
    """
    raw = _yourmt3_raw(y, sr)
    f0 = melody.pitch_track(y, sr)
    tuning = melody.estimate_tuning(f0[0], f0[1] > 0.5)
    onset = onset_envelope(y, sr)
    return Both(_round_notes(raw), tuning, refine(raw, onset, DETAIL, f0)[0], f0, onset)


def transcribe_both(y: np.ndarray, sr: int) -> Both:
    """扒谱流程用的人声转写：YourMT3+；没建好 tools/YourMT3 环境或运行失败时退回 SOME。"""
    try:
        return yourmt3_both(y, sr)
    except Exception as e:  # noqa: BLE001  环境没建、显存不够等
        log.warning("YourMT3+ 不可用（%s），人声改用 SOME", str(e).splitlines()[0][:120] if str(e) else type(e).__name__)
        return some_both(y, sr)


METHODS: dict[str, Callable[[np.ndarray, int], tuple[list[Note], float]]] = {
    "basic_pitch": basic_pitch,
    "some": some,
    "some_detail": some_detail,
    "rosvot": rosvot,
    "yourmt3": yourmt3,
    "yourmt3_refine": yourmt3_refine,
    "yourmt3_detail": yourmt3_detail,
}
DEFAULT = "yourmt3"


def both(y: np.ndarray, sr: int, method: str) -> Both:
    """用指定的方法转写，连保留经过音的版本一起给。不会退回别的方法"""
    model, _, post = method.partition("_")  # some_detail 这些是同一个模型换后处理，只换 notes
    if run := {"yourmt3": yourmt3_both, "some": some_both}.get(model):
        r = run(y, sr)
        if post == "detail":
            return replace(r, notes=r.detail)
        return replace(r, notes=METHODS[method](y, sr)[0]) if post else r
    notes, tuning = METHODS[method](y, sr)
    f0, onset = melody.pitch_track(y, sr), onset_envelope(y, sr)
    detail = refine([[n.onset, n.offset, float(n.pitch)] for n in notes], onset, DETAIL, f0)[0]
    return Both(notes, tuning, detail, f0, onset)


def transcribe(y: np.ndarray, sr: int, method: str = DEFAULT) -> tuple[list[Note], float]:
    return METHODS[method](y, sr)
