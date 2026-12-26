"""歌词：解析（纯文本 / LRC）→ 逐字单位 → 对分离后的主唱强制对齐 → 修正旋律音符、给音符挂字。

单位（Unit）是一个“字”：汉字、假名（拗音的小假名、促音、长音符并进前一个字）、拉丁字母的一个词。
对齐用 torchaudio 自带的 MMS_FA（多语种 wav2vec2 CTC 强制对齐，按罗马字对齐）：中文转拼音，日文转训令/黑本式罗马字。
对齐只给“字从哪里开始”的位置，结束时间不可靠（CTC 的尖峰输出，长元音大半落在 blank 上）。
"""

import re
import unicodedata
from dataclasses import dataclass, replace
from functools import cache

import numpy as np

F0_FRAME = 0.01  # melody.pitch_track 的帧长（秒）。不 import melody：它会加载 torch，评测的多进程里用不起
SMALL = set("ぁぃぅぇぉゃゅょゎゕゖァィゥェォャュョヮヵヶっッー〜～")  # 不单独成字，并进前一个
LRC_TAG = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
LRC_META = re.compile(r"^\s*\[[a-zA-Z]+:.*\]\s*$")
WORD = re.compile(r"[A-Za-z']+")


@dataclass
class Unit:
    text: str  # 显示的字
    line: int  # 第几行（从 0 起）
    roman: str = ""  # 对齐用的罗马字（a-z 和 '），空的字不参与对齐，时间按前后插值
    lrc: float | None = None  # LRC 给出的这一行的开始时间（只当粗参考）


@dataclass
class Syllable:
    text: str
    line: int
    start: float
    end: float
    aligned: bool = True  # False：没有罗马字，时间是插值出来的


def _kind(ch: str) -> str:
    o = ord(ch)
    if 0x3040 <= o <= 0x30FF or 0x31F0 <= o <= 0x31FF or 0xFF66 <= o <= 0xFF9F:
        return "kana"
    if 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF or 0xF900 <= o <= 0xFAFF or ch == "々":
        return "han"
    if ch.isascii() and (ch.isalpha() or ch == "'"):
        return "latin"
    return "other"


def parse(text: str) -> list[Unit]:
    """歌词文本（纯文本或 LRC）→ 逐字单位。LRC 的时间标签去掉，只记下行首时间。"""
    units: list[Unit] = []
    line_no = 0
    for raw in text.splitlines():
        if LRC_META.match(raw):
            continue
        tags = LRC_TAG.findall(raw)
        body = unicodedata.normalize("NFKC", LRC_TAG.sub("", raw)).strip()
        if not body:
            continue
        lrc = int(tags[0][0]) * 60 + float(tags[0][1]) if tags else None
        line_units: list[Unit] = []
        i = 0
        while i < len(body):
            ch = body[i]
            k = _kind(ch)
            if k == "latin":
                m = WORD.match(body, i)
                assert m
                line_units.append(Unit(m.group(), line_no))
                i = m.end()
                continue
            if k in ("kana", "han"):
                if ch in SMALL and line_units and _kind(line_units[-1].text[-1]) in ("kana", "han"):
                    line_units[-1].text += ch
                else:
                    line_units.append(Unit(ch, line_no))
            i += 1
        if line_units:
            line_units[0].lrc = lrc
            units += line_units
            line_no += 1
    romanize(units)
    return units


def language(units: list[Unit]) -> str:
    text = "".join(u.text for u in units)
    if any(_kind(c) == "kana" for c in text):
        return "ja"
    if any(_kind(c) == "han" for c in text):
        return "zh"
    return "latin"


def romanize(units: list[Unit]) -> None:
    """给每个单位填上 roman。日文的汉字读音按整行（上下文）取，再分给各个汉字。原地改。"""
    lang = language(units)
    for line in sorted({u.line for u in units}):
        us = [u for u in units if u.line == line]
        if lang == "ja":
            _romanize_ja(us)
        else:
            for u in us:
                if _kind(u.text[0]) == "latin":
                    u.roman = u.text.lower()
                elif _kind(u.text[0]) == "han":
                    u.roman = _pinyin(u.text)


def _pinyin(text: str) -> str:
    from pypinyin import Style, lazy_pinyin

    return re.sub(r"[^a-z]", "", "".join(lazy_pinyin(text, style=Style.NORMAL, v_to_u=False)))


@cache
def _kakasi():
    import pykakasi

    return pykakasi.kakasi()


def _kana_roman(kana: str) -> str:
    """假名 → 罗马字。促音、长音符不发新的音，去掉。"""
    kana = "".join(c for c in kana if c not in "っッー〜～")
    if not kana:
        return ""
    return re.sub(r"[^a-z]", "", "".join(t["hepburn"] for t in _kakasi().convert(kana)))


def _mora_split(hira: str) -> list[str]:
    """平假名读音切成拍（小假名并进前一拍）。"""
    out: list[str] = []
    for c in hira:
        if c in SMALL and out:
            out[-1] += c
        else:
            out.append(c)
    return out


def _romanize_ja(us: list[Unit]) -> None:
    """一行日文：先按整行取每个字的平假名读音，再转罗马字。"""
    text = "".join(u.text for u in us)
    reading: list[str] = []  # text 里每个字符的读音（平假名）
    for tok in _kakasi().convert(text):
        orig, hira = tok["orig"], tok["hira"]
        if all(_kind(c) != "han" for c in orig):
            reading += [_kakasi().convert(c)[0]["hira"] if _kind(c) == "kana" else "" for c in orig]
            continue
        # 前后的假名（送假名）读音就是自己，中间的汉字分剩下的读音
        a = 0
        while a < len(orig) and _kind(orig[a]) == "kana":
            a += 1
        b = len(orig)
        while b > a and _kind(orig[b - 1]) == "kana":
            b -= 1
        head, core, tail = orig[:a], orig[a:b], orig[b:]
        head_r = _kakasi().convert(head)[0]["hira"] if head else ""
        tail_r = _kakasi().convert(tail)[0]["hira"] if tail else ""
        mid = hira
        if head_r and mid.startswith(head_r):
            mid = mid[len(head_r):]
        if tail_r and mid.endswith(tail_r):
            mid = mid[: len(mid) - len(tail_r)]
        # 几个汉字连在一起时按拍数平分读音（只是近似：拿不到每个字各自的读音）
        moras = _mora_split(mid)
        n = len(core)
        cuts = [round(i * len(moras) / n) for i in range(n + 1)]
        reading += [_kakasi().convert(c)[0]["hira"] for c in head]
        reading += ["".join(moras[cuts[i]:cuts[i + 1]]) for i in range(n)]
        reading += [_kakasi().convert(c)[0]["hira"] for c in tail]
    pos = 0
    for u in us:
        r = "".join(reading[pos:pos + len(u.text)])
        pos += len(u.text)
        u.roman = u.text.lower() if _kind(u.text[0]) == "latin" else _kana_roman(r)


# ---------------------------------------------------------------- 对齐

FA_SR = 16000
FA_HOP = 320  # wav2vec2 的帧移：20ms
CHUNK = 20.0  # 长音频分段算 CTC 输出（注意力的显存随长度平方涨），每段前后多看 CONTEXT 秒
CONTEXT = 2.0


@cache
def _fa_model():
    import torch
    from torchaudio.pipelines import MMS_FA

    from .device import DEVICE

    model = MMS_FA.get_model(with_star=False).to(DEVICE).eval()
    return model, MMS_FA.get_dict(star=None), torch.device(DEVICE)


def emission(y: np.ndarray, sr: int) -> np.ndarray:
    """MMS_FA 的逐帧（20ms）log 概率，(帧数, 词表大小)。长音频分段算再拼起来。"""
    import librosa
    import torch

    model, _, dev = _fa_model()
    y16 = librosa.resample(y, orig_sr=sr, target_sr=FA_SR) if sr != FA_SR else y
    y16 = y16 / (np.abs(y16).max() + 1e-9)
    n_frames = len(y16) // FA_HOP
    out = []
    chunk, ctx = int(CHUNK * FA_SR / FA_HOP), int(CONTEXT * FA_SR / FA_HOP)
    with torch.inference_mode():
        for f0 in range(0, n_frames, chunk):
            a, b = max(0, f0 - ctx), min(n_frames, f0 + chunk + ctx)
            x = torch.from_numpy(y16[a * FA_HOP:b * FA_HOP].astype(np.float32))[None].to(dev)
            em, _ = model(x)
            em = torch.log_softmax(em[0], -1).cpu().numpy()
            keep = em[f0 - a: f0 - a + min(chunk, n_frames - f0)]
            if len(keep) < min(chunk, n_frames - f0):  # 模型输出比 n_frames 少一两帧
                keep = np.pad(keep, ((0, min(chunk, n_frames - f0) - len(keep)), (0, 0)), mode="edge")
            out.append(keep)
    return np.concatenate(out) if out else np.zeros((0, 29), np.float32)


def align(y: np.ndarray, sr: int, units: list[Unit], em: np.ndarray | None = None) -> list[Syllable]:
    """强制对齐：每个字的起止时间。没有罗马字的字按前后插值。"""
    import torch
    import torchaudio.functional as F

    _, vocab, _ = _fa_model()
    em = emission(y, sr) if em is None else em
    tokens: list[int] = []
    owner: list[int] = []  # 每个 token 属于第几个字
    for i, u in enumerate(units):
        for c in u.roman:
            if c in vocab:
                tokens.append(vocab[c])
                owner.append(i)
    sec = FA_HOP / FA_SR
    starts = np.full(len(units), np.nan)
    ends = np.full(len(units), np.nan)
    if tokens:
        repeats = sum(a == b for a, b in zip(tokens, tokens[1:]))
        if len(em) < len(tokens) + repeats:
            raise ValueError("音频太短，放不下这么多歌词")
        ali, scores = F.forced_align(torch.from_numpy(em)[None], torch.tensor([tokens], dtype=torch.int32), blank=0)
        spans = F.merge_tokens(ali[0], scores[0].exp())
        for k, s in enumerate(spans):
            i = owner[k]
            if np.isnan(starts[i]):
                starts[i] = s.start * sec
            ends[i] = s.end * sec
    out = []
    known = np.flatnonzero(~np.isnan(starts))
    for i, u in enumerate(units):
        if not np.isnan(starts[i]):
            out.append(Syllable(u.text, u.line, float(starts[i]), float(ends[i])))
            continue
        # 插值：夹在前后两个对齐了的字中间
        prev = known[known < i]
        nxt = known[known > i]
        a = ends[prev[-1]] if len(prev) else (starts[nxt[0]] if len(nxt) else 0.0)
        b = starts[nxt[0]] if len(nxt) else a
        out.append(Syllable(u.text, u.line, float(a), float(max(a, b)), aligned=False))
    return out


# ---------------------------------------------------------------- 用字边界修正音符


@dataclass
class FixParams:
    """字边界当作切分的先验（倾向，不是硬规定）：一字多音（melisma）照样保留。

    默认值是 GTSinger 日文、中文 960 句（清唱和混伴奏再分离两种条件）上搜出来的（scripts/eval_lyrics.py fit），
    YourMT3+ 和 SOME 选出的相同；按语种两折交叉验证的留出分数见 README。
    主要作用来自 snap（字的起音挪到字起点），split 有小幅帮助，merge 几乎不变，drop 在评测数据上量不出来
    （里面没有和声、混响残留），默认关。
    """

    lag: float = -0.02  # 字起点整体平移（秒）：对齐器的系统偏差，CTC 往往比辅音起点晚
    near: float = 0.2  # 音符起点离字起点这么近就算“这个字的起音”（模型的起音多在元音上，比字头晚几十毫秒）
    split: float | None = 0.15  # 一个音跨过字起点、两边都至少这么长：在字起点切开（同音连唱）。None 不切
    snap: float = 1.0  # “这个字的起音”往字起点挪：新起点 = (1-snap)·原起点 + snap·字起点。0 不挪
    merge_step: int = 1  # 同一个字里、离字起点远的相邻两音：音高差不超过它……
    merge_frag: float = 0.2  # ……且较短的一段短于这么多秒（颤音、滑音碎片），就并成一个；同音高总是并。merge_step<0 不并
    drop: float | None = None  # 起点不在任何字的时间段里的音扔掉（没有歌词处的和声、混响残留）。None 不扔
    # 字的时间段：[字起点 - near, 下一个字起点)，但最多到对齐给的字尾再往后 drop 秒（句末长音）
    repitch: bool = True  # 音高改用 CREPE 在这个音中段的中位数（主体有声、和原音高差不到 1.5 个半音时）


def fix_notes(notes, syllables: list[Syllable], f0: tuple[np.ndarray, np.ndarray] | None = None,
              params: FixParams | None = None):
    """用字的起止修正一条旋律（已按时间排序的单音音符）。返回 (新音符, 每个音符的字)：字是 None 表示这个音
    接着唱前一个字（一字多音）。f0 是 melody.pitch_track 的 (音高, 置信度)，已减去音准偏移；没有时切开的两半沿用原音高。
    """
    p = params or FixParams()
    starts = np.array(sorted(max(0.0, s.start + p.lag) for s in syllables if s.aligned)) if syllables else np.zeros(0)
    ns = [replace(n) for n in sorted(notes, key=lambda n: n.onset)]

    def nearest(t: float) -> float:
        if not len(starts):
            return np.inf
        k = np.searchsorted(starts, t)
        return min(abs(t - starts[j]) for j in (k - 1, k) if 0 <= j < len(starts))

    # 1. 没有字的地方的音扔掉
    if p.drop is not None and syllables:
        syl = sorted(syllables, key=lambda s: s.start)
        nxt = [s.start for s in syl[1:]] + [np.inf]
        spans = np.array([[s.start + p.lag - p.near, min(t, max(s.end, s.start) + p.drop) + p.lag]
                          for s, t in zip(syl, nxt)])
        ns = [n for n in ns if np.any((spans[:, 0] <= n.onset) & (n.onset < spans[:, 1]))]

    # 2. 跨过字起点的长音在字起点切开（同音连唱被并成了一个音）
    if p.split is not None:
        out = []
        for n in ns:
            cuts = starts[(starts >= n.onset + p.split) & (starts <= n.offset - p.split)].tolist()
            if not cuts:
                out.append(n)
                continue
            edges = [n.onset, *cuts, n.offset]
            for a, b in zip(edges, edges[1:]):
                q = body_pitch(f0, a, b) if f0 is not None else None
                pitch = int(round(q)) if q is not None and abs(q - n.pitch) <= 2.5 else n.pitch
                out.append(replace(n, onset=float(a), offset=float(b), pitch=pitch))
        ns = out

    # 3. 字的起音挪到字起点上
    if p.snap > 0 and ns:
        onsets = np.array([n.onset for n in ns])
        for t in starts:
            i = int(np.argmin(np.abs(onsets - t)))
            if abs(onsets[i] - t) > p.near:
                continue
            old = ns[i].onset
            t = (1 - p.snap) * old + p.snap * t
            if t >= ns[i].offset - 0.03 or (i > 0 and t <= ns[i - 1].onset + 0.03):
                continue
            ns[i].onset = onsets[i] = float(t)
            if i > 0 and (ns[i - 1].offset > t or abs(ns[i - 1].offset - old) < 0.03):
                ns[i - 1].offset = float(t)

    # 4. 同一个字里的碎片合并（颤音、滑音被切开）
    if p.merge_step >= 0:
        out = []
        for n in ns:
            if out:
                prev = out[-1]
                step = abs(n.pitch - prev.pitch)
                inside = nearest(n.onset) > p.near and n.onset - prev.offset < 0.05
                if inside and (step == 0 or (step <= p.merge_step and min(n.duration, prev.duration) < p.merge_frag)):
                    if n.duration > prev.duration:
                        prev.pitch = n.pitch
                    prev.offset = n.offset
                    continue
            out.append(n)
        ns = out

    # 5. 按 CREPE 重估音高
    if p.repitch and f0 is not None:
        for n in ns:
            q = body_pitch(f0, n.onset, n.offset)
            if q is not None and abs(q - n.pitch) <= 1.5:
                n.pitch = int(round(q))

    return ns, attach(ns, syllables, p)


def body_pitch(f0: tuple[np.ndarray, np.ndarray], a: float, b: float) -> float | None:
    """[a, b) 中间 60% 的有声帧音高中位数（避开字头辅音和收尾滑音）；有声帧不到六成时 None。"""
    midi, conf = f0
    d = b - a
    i0, i1 = int((a + 0.2 * d) / F0_FRAME), int((b - 0.2 * d) / F0_FRAME) + 1
    v = conf[i0:i1] > 0.5
    if v.sum() < 3 or v.mean() <= 0.6:
        return None
    return float(np.median(midi[i0:i1][v]))


def attach(notes, syllables: list[Syllable], params: FixParams | None = None) -> list[str | None]:
    """给每个音符挂字：字挂在起点离字起点最近（near 以内）的音上，找不到就挂在盖住字起点的音上；
    同一个音上落了几个字就连起来。没挂字的音是 None（接着唱前一个字）。"""
    p = params or FixParams()
    out: list[str | None] = [None] * len(notes)
    on = np.array([n.onset for n in notes])
    for s in syllables:
        t = s.start + p.lag
        if not len(on):
            break
        i = int(np.argmin(np.abs(on - t)))
        if abs(on[i] - t) > p.near:
            cover = [j for j, n in enumerate(notes) if n.onset <= t < n.offset]
            if not cover:
                later = np.flatnonzero(on > t)  # 字落在音和音之间：挂到后一个音上
                if not len(later) or on[later[0]] - t > 0.5:
                    continue
                cover = [int(later[0])]
            i = cover[0]
        out[i] = (out[i] or "") + s.text
    return out
