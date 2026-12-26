"""把 Guitar Pro 导出的矢量 PDF 六线谱还原成 alphaTex。

谱面上的数字是真正的文字，符号是固定的矢量图形，按形状和坐标就能读准，不用识图。
每个小节都自己核对：时值加起来等于拍号、六线谱和简谱一致、没有剩下不认识的图形；对不上的小节列在 warnings 里。
"""

import itertools
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from fractions import Fraction as F

import pymupdf

GAP = 6.38  # 弦距；页面坐标都先缩放到这个弦距
OPEN = (64, 59, 55, 50, 45, 40)
DEGREE = {1: 0, 2: 2, 3: 4, 4: 5, 5: 7, 6: 9, 7: 11}
TIME_DIGITS = {22: 1, 31: 2, 42: 3, 32: 4, 30: 5, 29: 6, 25: 7, 16: 8}
BEND_TEXT = {"¼": 1, "½": 2, "¾": 3, "full": 4, "1¼": 5, "1½": 6, "1¾": 7, "2": 8, "2½": 10, "3": 12}
TUPLET = {3: 2, 5: 4, 6: 4, 7: 4, 9: 8, 10: 8, 11: 8, 12: 8, 13: 8}

# 有的导出设置把符号画成 SMuFL 字体里的字，对应到同名的图形；带 h 的是图形高度
GLYPHS = {
    0xE4E3: ("rest1", 4), 0xE4E4: ("rest2", 3), 0xE4E5: ("rest4", 12), 0xE4E6: ("rest8", 7), 0xE4E7: ("rest16", 12), 0xE4E8: ("rest32", 16),
    0xE1E7: ("aug", 1.7), 0xF477: ("octave", 2), 0xE241: ("flag1", 14), 0xE243: ("flag2", 14), 0xE260: ("flat", 9), 0xE262: ("sharp", 9),
    0xE100: ("slashhead", 6), 0xE103: ("slashhead", 6), 0xE107: ("slashhead", 6), 0xEAB2: ("vibrato", 3), 0xEB78: ("bendhead", 3), 0xEB7C: ("bendhead", 3),
    0xE1D5: ("quarter", 8), 0xE06D: ("clef", 26),
}  # fmt: skip


class PdfScoreError(ValueError):
    """这份 PDF 读不了，消息直接给用户看"""


@dataclass
class Text:
    t: str
    font: str
    size: float
    x0: float
    x1: float
    y: float
    used: bool = False

    @property
    def x(self) -> float:
        return (self.x0 + self.x1) / 2


@dataclass
class Shape:
    kind: str
    x0: float
    y0: float
    x1: float
    y1: float
    pts: list[tuple[float, float]]
    used: bool = False
    n: int = 0

    @property
    def x(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def y(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def w(self) -> float:
        return self.x1 - self.x0

    @property
    def h(self) -> float:
        return self.y1 - self.y0


@dataclass
class Note:
    string: int  # 0 是最细的弦
    fret: int
    x0: float = 0
    x1: float = 0
    paren: bool = False
    dead: bool = False
    harmonic: bool = False
    tie: bool = False
    fx: set[str] = field(default_factory=set)
    bend: list[int] = field(default_factory=list)


@dataclass
class Beat:
    x: float
    grace: bool = False
    rest: bool = False
    notes: list[Note] = field(default_factory=list)
    dur: int = 1
    dots: int = 0
    tuplet: int = 0
    stem: Shape | None = None
    fx: set[str] = field(default_factory=set)
    lyric: str = ""
    slash: bool = False

    @property
    def length(self) -> F:
        if self.grace:
            return F(0)
        value = F(4, self.dur) * (2 - F(1, 2**self.dots))
        return value * F(TUPLET.get(self.tuplet, self.tuplet), self.tuplet) if self.tuplet else value

    def on(self, string: int) -> Note | None:
        return next((n for n in self.notes if n.string == string), None)


@dataclass
class Digit:
    """简谱里的一个音"""

    x: float
    n: int  # 0 休止，-1 是死音 X
    grace: bool
    length: F = F(1)
    accidental: int = 0
    dots: int = 0


@dataclass
class Bar:
    number: int
    x0: float
    x1: float
    meter: tuple[int, int]
    beats: list[Beat] = field(default_factory=list)
    digits: list[Digit] = field(default_factory=list)
    key: tuple[str, int] | None = None
    tempo: float = 0
    section: tuple[str, str] | None = None
    repeat_open: bool = False
    repeat_close: bool = False
    endings: list[int] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # 没把握的地方
    multirest: bool = False  # 多小节休止的第一小节，后面的还没补出来（_expand_rests）


@dataclass
class System:
    """一行谱"""

    top: float
    left: float
    bars: list[Bar] = field(default_factory=list)

    @property
    def bottom(self) -> float:
        return self.top + 5 * GAP

    @property
    def beats(self) -> list[Beat]:
        return [b for bar in self.bars for b in bar.beats]


@dataclass
class PdfScore:
    title: str = ""
    subtitle: str = ""
    artist: str = ""
    tab: str = ""
    capo: int = 0
    swing: str = ""
    electric: bool = False
    bars: list[Bar] = field(default_factory=list)
    others: list["PdfScore"] = field(default_factory=list)  # 合谱的其他轨

    @property
    def warnings(self) -> list[dict]:
        found: dict[int, dict[str, None]] = defaultdict(dict)
        for score in [self, *self.others]:
            for b in score.bars:
                if b.notes:
                    found[b.number].update(dict.fromkeys(b.notes))
        return [{"bar": n, "text": "；".join(notes)} for n, notes in sorted(found.items())]


# ---- 页面 → 文字和图形


def _filled(ops: str, w: float, h: float) -> str:
    n = len(ops)
    if n == 1:
        if h > 20 and w < 3:
            return "bar" if w < 1.4 else "thickbar"
        if w > 300:
            return "ignore"
        return "multirest" if h < 4 and w > 20 else "ignore"
    if ops == "cc":
        return "arc"
    if ops == "llll":
        return "under" if h < 1.2 else "beam" if h < 3 else "slashhead"
    if ops == "cccc":
        return "staccato" if w < 1.55 else "aug" if w < 1.9 else "octave"
    exact = {
        10: "flag1", 25: "flag2" if h > 12 else "", 19: "rest8", 34: "rest16", 45: "rest32", 35: "rest4",
        36: "clef", 67: "sharp", 37: "sharp2" if h < 5 else "", 24: "flat" if w < 4 else "", 18: "vibrato" if h < 4 else "simile",
        7: "quarter" if h < 12 else "swing", 21: "swing", 33: "swing" if h < 5 else "dynamic", 6: "swing" if w < 5 else "ignore",
        61: "trill", 59: "dynamic", 71: "dynamic", 75: "dynamic", 55: "segno",
    }.get(n)  # fmt: skip
    if exact:
        return exact
    if n == 8:
        if ops[0] == "l" and h < 3.5:
            return "rest2"
        return ("bendhead" if h < 4.5 else "brushhead") if ops[0] == "c" else "tremolo"
    if n == 12:
        return "tremolo" if h > 9 and w < 6 else "deadhead"
    if n == 14:
        return "arpeggio" if w < 3 else "arpeggiohead" if h > 9 else "trillwave" if h < 3 else "unknown"
    if n == 16 and h < 7:
        return "accent" if w < 7 else "fermata"
    if n == 32 and w > 12:
        return "coda"
    if n in TIME_DIGITS and w > 4:
        return "time" if h < 9.6 else "bignumber"
    return "bignumber" if h > 9.6 and w > 12 else "unknown"


def _read_page(page: pymupdf.Page) -> tuple[list[Text], list[Shape], list[System]] | None:
    raw = page.get_drawings()
    lines: list[tuple[float, float, float]] = []
    for g in raw:
        if g["type"] == "s" and (g["width"] or 0) < 0.3:
            lines += [(i[1].y, min(i[1].x, i[2].x), max(i[1].x, i[2].x)) for i in g["items"] if i[0] == "l" and abs(i[1].y - i[2].y) < 0.05]
    ys = sorted({round(y, 1) for y, _, _ in lines})
    ys = [y for i, y in enumerate(ys) if i == 0 or y - ys[i - 1] > 1]
    if not ys:
        return None
    gap = min((round(b - a, 1) for a, b in itertools.pairwise(ys)), default=GAP)
    staves, i = [], 0
    while i < len(ys):
        j = i
        while j + 1 < len(ys) and ys[j + 1] - ys[j] < gap * 1.2:
            j += 1
        staves.append(ys[i : j + 1])
        i = j + 1
    if any(len(s) != 6 for s in staves):
        raise PdfScoreError("目前只支持六弦吉他的单轨谱")
    k = GAP / ((staves[0][-1] - staves[0][0]) / 5)
    systems = [System(s[0] * k, min(x0 for y, x0, _ in lines if s[0] - 1 < y < s[-1] + 1) * k) for s in staves]

    shapes: list[Shape] = []

    def add(kind: str, pts: list, n: int = 0) -> None:
        q = [(p[0] * k, p[1] * k) for p in pts]
        xs, zs = [p[0] for p in q], [p[1] for p in q]
        shapes.append(Shape(kind, min(xs), min(zs), max(xs), max(zs), q, n=n))

    for g in raw:
        r, items = g["rect"], g["items"]
        box = [(r.x0, r.y0), (r.x1, r.y1)]
        ops = "".join(i[0][0] for i in items)
        w, h = r.width * k, r.height * k
        if g["type"] != "s":
            kind = _filled(ops, w, h)
            if kind == "arc":
                a, b = sorted([tuple(items[0][1]), tuple(items[0][4])])
                shapes.append(Shape("arc", a[0] * k, r.y0 * k, b[0] * k, r.y1 * k, [(a[0] * k, a[1] * k), (b[0] * k, b[1] * k)]))
            elif kind != "ignore":
                add(kind, box, len(ops))
            continue
        width = g["width"] * k
        dashed = not g.get("dashes", "[] 0").startswith("[]")
        if width < 0.3:
            continue
        if ops == "cccc" and abs(width - 0.68) < 0.1:
            add("circle", box)
            continue
        if ops == "r":
            add("box", box)
            continue
        if ops in ("ll", "cc") and abs(width - 0.68) < 0.1:
            add("tuplet", box)
            continue
        for it in items:
            a, b = (it[1], it[4]) if it[0] == "c" else (it[1], it[2])
            ends = [tuple(a), tuple(b)]
            horizontal, vertical = abs(a.y - b.y) < 0.1, abs(a.x - b.x) < 0.1
            if width < 0.6:
                add("bend" if it[0] == "c" else "stem" if vertical else "hold", ends)
            elif width > 0.85:
                add("dash", ends)
            elif vertical:
                add("tick" if dashed or abs(a.y - b.y) * k < 3.5 else "vline", ends)
            else:
                add("range" if horizontal and dashed else "hline" if horizontal else "slide", ends)

    texts: list[Text] = []
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", []):
            for s in line["spans"]:
                run: list = []
                size = round(s["size"] * k, 1)
                if "Bravura" in s["font"]:
                    for c in s["chars"]:
                        code, x0, x1, y = ord(c["c"]), c["bbox"][0], c["bbox"][2], c["origin"][1]
                        if 0xE080 <= code <= 0xE089:
                            n = next((n for n, digit in TIME_DIGITS.items() if digit == code - 0xE080), 0)
                            add("time", [(x0, y - 4), (x1, y + 4)], n)
                        elif code in GLYPHS:
                            kind, h = GLYPHS[code]
                            add(kind, [(x0, y - h / 2 / k), (x1, y + h / 2 / k)])
                    continue
                for c in [*s["chars"], None]:
                    space = c["bbox"][0] - run[-1]["bbox"][2] if run and c else 0
                    # 挨得近的两个品位也是两个数字；同一个数字里的字符紧贴着
                    apart = space > (0.25 if "Arial" in s["font"] else 1.2) or "Arial" in s["font"] and space < -1.5
                    if run and (c is None or c["c"].isspace() or apart):
                        b0, b1 = run[0]["bbox"], run[-1]["bbox"]
                        texts.append(Text("".join(q["c"] for q in run), s["font"], size, b0[0] * k, b1[2] * k, (b0[1] + b0[3]) / 2 * k))
                        run = []
                    if c is not None and not c["c"].isspace():
                        run.append(c)
    return texts, shapes, systems


# ---- 一行谱


class _SystemReader:
    def __init__(self, sys: System, texts: list[Text], shapes: list[Shape], meter: tuple[int, int], first: int) -> None:
        self.sys, self.texts, self.shapes, self.meter, self.first = sys, texts, shapes, meter, first
        self.top, self.bot = sys.top, sys.bottom
        big = [t.y for t in texts if self._is_digit(t) and t.size > 9]
        self.jy = Counter(round(y) for y in big).most_common(1)[0][0] if big else None

    def _is_digit(self, t: Text) -> bool:
        ok = "Times" in t.font and "Bold" not in t.font and "-75" not in t.font and (abs(t.size - 9.8) < 0.35 or abs(t.size - 7.3) < 0.2)
        if any(q.t == "=" and abs(q.y - t.y) < 3 and 0 <= t.x0 - q.x1 < 12 for q in self.texts):  # 速度
            return False
        return ok and t.y < self.top - 8 and re.fullmatch(r"[0-7X]+", t.t) is not None

    def take(self, kind: str, y0: float = -1e9, y1: float = 1e9) -> list[Shape]:
        return [s for s in self.shapes if s.kind == kind and not s.used and y0 <= s.y <= y1]

    def bar_at(self, x: float) -> Bar:
        return next((b for b in self.sys.bars if x < b.x1), self.sys.bars[-1])

    def read(self) -> None:
        self._bars()
        for bar in self.sys.bars:
            self._tab(bar)
            if self.jy is not None:
                self._jianpu(bar)
        self._tuplets()

    def _bars(self) -> None:
        lines = sorted(self.take("bar", self.top, self.bot) + self.take("thickbar", self.top, self.bot), key=lambda s: s.x0)
        groups: list[list[Shape]] = []
        for s in lines:
            s.used = True
            if groups and s.x0 - groups[-1][-1].x1 < 5:
                groups[-1].append(s)
            else:
                groups.append([s])
        numbers = sorted((t for t in self.texts if abs(t.size - 6) < 0.3 and t.t.isdigit() and t.y < self.top - 4), key=lambda t: t.x)
        for t in numbers:
            t.used = True
        opened = None
        extra = len(groups) == len(numbers) + 1 if numbers else groups and groups[0][0].kind == "thickbar"
        if extra:  # 行首的反复开始记号
            opened = groups.pop(0)
        if not groups or numbers and len(groups) != len(numbers):
            raise PdfScoreError("小节线和小节号对不上，这份 PDF 的排版不认识")
        left = self.sys.left if opened is None else opened[-1].x1
        for i, group in enumerate(groups):  # 有的谱不印小节号，接着上一行数
            self.sys.bars.append(Bar(int(numbers[i].t) if numbers else self.first + i, left, group[0].x0, self.meter))
            left = group[-1].x1
        for i, group in enumerate(([opened] if opened else [[]]) + groups):
            if len(group) < 2:
                continue
            for s in [s for k in ("octave", "aug", "staccato") for s in self.take(k, self.top, self.bot)]:
                thick = next((g for g in group if g.kind == "thickbar"), None)
                if thick is None or abs((s.y - self.top) / GAP - 2.5) > 1.3:
                    continue
                if 0 < s.x0 - group[-1].x1 < 5 and i < len(self.sys.bars):
                    self.sys.bars[i].repeat_open = s.used = True
                elif 0 < group[0].x0 - s.x1 < 5 and i > 0:
                    self.sys.bars[i - 1].repeat_close = s.used = True
        for s in self.take("vline", -1e9, self.bot):  # 行首竖线
            s.used = s.x0 < self.sys.left + 1
        for bar in self.sys.bars:
            top, low, first_x = [], [], None
            start = self.sys.left if bar is self.sys.bars[0] else bar.x0
            for s in sorted(self.take("time", self.top, self.bot), key=lambda s: s.x):
                if start - 1 < s.x < bar.x1:
                    s.used = True
                    first_x = s.x if first_x is None else first_x
                    if s.x - first_x > 12:  # 行尾预告下一行的拍号
                        continue
                    (top if s.y < self.top + 2.5 * GAP else low).append(TIME_DIGITS[s.n])
            if top and low:
                self.meter = (int("".join(map(str, top))), int("".join(map(str, low))))
            bar.meter = self.meter

    def _split_runs(self, bar: Bar) -> None:
        """排得太密时相邻两拍的品位会连成一个数（12 14 → 1214），底下有两根符干就拆开"""
        stems = [s.x for s in self.take("stem", self.top + GAP / 2, self.bot + 22) if s.y1 > self.bot + 8]
        under = lambda x: any(abs(q - x) < 1.2 for q in stems)
        for t in [t for t in self.texts if "Times" not in t.font and bar.x0 < t.x < bar.x1 and self.top - 4 < t.y < self.bot + 4 and re.fullmatch(r"\d{2,4}", t.t)]:
            step = (t.x1 - t.x0) / len(t.t)
            for i in range(1, len(t.t)):
                cut = t.x0 + step * i
                if under((t.x0 + cut) / 2) and under((cut + t.x1) / 2):
                    self.texts += [Text(t.t[:i], t.font, t.size, t.x0, cut, t.y), Text(t.t[i:], t.font, t.size, cut, t.x1, t.y)]
                    t.used = True
                    break

    def _tab(self, bar: Bar) -> None:
        inside = lambda o: bar.x0 - 1 < o.x < bar.x1 + 1
        beats: list[Beat] = []
        small = []
        self._split_runs(bar)
        for t in sorted((t for t in self.texts if "Times" not in t.font and inside(t) and self.top - 4 < t.y < self.bot + 4 and not t.used), key=lambda t: t.x):
            m = re.fullmatch(r"([(<]?)(\d+|X)[)>]?", t.t)
            if not m:
                continue
            t.used = True
            grace = t.size < 6
            if grace and m[1] == "(":  # 颤音的另一个音
                small.append((t, int(m[2]) if m[2] != "X" else 0))
                continue
            note = Note(round((t.y - self.top) / GAP), 0 if m[2] == "X" else int(m[2]), t.x0, t.x1, m[1] == "(", m[2] == "X", m[1] == "<")
            same = next((b for b in beats if b.grace == grace and abs(b.x - t.x) < 3.5 and not b.on(note.string)), None)
            if same is None:
                beats.append(Beat(t.x, grace, notes=[note]))
            else:
                same.notes.append(note)
        for t, fret in small:
            owner = max((b for b in beats if b.x < t.x), key=lambda b: b.x, default=None)
            note = owner and owner.on(round((t.y - self.top) / GAP))
            if note:
                note.fx.add(f"tr ({fret} 32)")
        for kind, dur in (("rest1", 1), ("rest2", 2), ("rest4", 4), ("rest8", 8), ("rest16", 16), ("rest32", 32)):
            for s in self.take(kind, self.top, self.bot):
                if inside(s):
                    s.used = True
                    whole = kind == "rest2" and s.y < self.top + 1.5 * GAP
                    beats.append(Beat(s.x, rest=True, dur=1 if whole else dur))
        for s in self.take("deadhead", self.top, self.bot) + self.take("slashhead", self.top, self.bot):
            if inside(s):
                s.used = True
                beats.append(Beat(s.x, slash=True))
        for s in self.take("stem", self.top + GAP / 2, self.bot + 22):
            if not inside(s) or s.y1 < self.bot + 8:
                continue
            s.used = True
            beat = min((b for b in beats if not b.grace and not b.rest and b.stem is None and abs(b.x - s.x) < (6 if b.slash else 3)), key=lambda b: abs(b.x - s.x), default=None)
            if beat is None:  # 同小节内的延音不印数字，只有符干
                beat = Beat(s.x)
                beats.append(beat)
            beat.stem = s
        for b in beats:
            if b.rest or b.grace or b.stem is None:
                continue
            if b.stem.h < 8:
                b.dur = 2
                continue
            levels = 0
            for s in self.shapes:
                if not self.top < s.y < self.bot + 22:
                    continue
                if s.kind in ("flag1", "flag2") and abs(s.x0 - b.stem.x) < 1.2:
                    levels += int(s.kind[-1])
                elif s.kind == "beam" and s.x0 - 1 <= b.stem.x <= s.x1 + 1:
                    levels += 1
                else:
                    continue
                s.used = True
            b.dur = 4 * 2**levels
        for s in self.take("circle", self.top - 6, self.bot + 6):
            owner = min((b for b in beats if inside(s) and b.notes), key=lambda b: abs(b.x - s.x), default=None)
            if owner and abs(owner.x - s.x) < 2.5:
                s.used = True
                if owner.dur > 2:
                    bar.notes.append("时值和圆圈不一致")
        for s in self.take("aug", self.top - 2, self.bot + 22):
            owner = max((b for b in beats if inside(s) and not b.grace and 0 < s.x - b.x < 12), key=lambda b: b.x, default=None)
            if owner:
                s.used = True
                owner.dots += 1
        beats.sort(key=lambda b: b.x)
        for s in self.take("multirest"):
            if inside(s):
                s.used = True
                bar.multirest = True
        bar.beats = beats

    def _jianpu(self, bar: Bar) -> None:
        jy = self.jy
        inside = lambda o: bar.x0 - 1 < o.x < bar.x1 + 1
        digits: list[Digit] = []
        for t in self.texts:
            if self._is_digit(t) and abs(t.y - jy) < 4 and inside(t) and not t.used:
                t.used = True
                step = (t.x1 - t.x0) / len(t.t)
                digits += [Digit(t.x0 + step * (i + 0.5), -1 if c == "X" else int(c), t.size < 8.5) for i, c in enumerate(t.t)]
        digits.sort(key=lambda d: d.x)
        for t in self.texts:
            m = re.fullmatch(r"1=([A-Ga-g]?)", t.t)
            if m and abs(t.y - jy) < 5 and (self.sys.left if bar is self.sys.bars[0] else bar.x0) - 26 < t.x < bar.x1 - 10 and not t.used:
                t.used = True
                name = m[1]
                if not name:  # 1=♭B 被升降号隔开
                    nxt = min((q for q in self.texts if re.fullmatch("[A-Ga-g]", q.t) and 0 < q.x0 - t.x1 < 12 and abs(q.y - t.y) < 3), key=lambda q: q.x0, default=None)
                    if nxt:
                        nxt.used, name = True, nxt.t
                sign = 0
                for kind, v in (("sharp", 1), ("flat", -1)):
                    for s in self.take(kind, jy - 12, jy + 8):
                        if t.x1 - 3 < s.x < t.x1 + 8 and s.h > 8.8:
                            s.used, sign = True, v
                if name:
                    # 换调记号印在小节线前面时属于下一小节
                    after = digits and t.x > digits[-1].x
                    target = next((b for b in self.sys.bars if b.x0 > t.x), bar) if after else bar
                    target.key = (name, sign)
        bar.digits = digits
        if not digits:
            return
        for s in self.take("dash", jy - 10, jy + 10):
            owner = max((d for d in digits if inside(s) and d.x < s.x and not d.grace), key=lambda d: d.x, default=None)
            if owner:
                s.used = True
                owner.length += 1
        for s in [s for s in self.shapes if s.kind == "under" and jy < s.y < jy + 24]:
            for d in digits:
                if s.x0 - 1 <= d.x <= s.x1 + 1:
                    s.used = True
                    d.length = d.length if d.grace else d.length / 2
        for kind in ("octave", "aug", "sharp", "sharp2", "flat"):
            for s in self.take(kind, jy - 30, self.top - 5):
                if not inside(s):
                    continue
                if kind == "octave":
                    owner = min(digits, key=lambda d: abs(d.x - s.x))
                    s.used = abs(owner.x - s.x) < 2.4
                elif kind == "aug":
                    owner = max((d for d in digits if 0 < s.x - d.x < 14 and abs(s.y - jy) < 6), key=lambda d: d.x, default=None)
                    if owner:
                        s.used = True
                        owner.dots += 1
                else:
                    owner = min((d for d in digits if 0 < d.x - s.x < 9), key=lambda d: d.x, default=None)
                    if owner:
                        s.used = True
                        owner.accidental = {"sharp": 1, "sharp2": 2, "flat": -1}[kind]
        for d in digits:
            d.length *= 2 - F(1, 2**d.dots)

    def _tuplets(self) -> None:
        def spans(y0: float, y1: float) -> list[tuple[float, float, int]]:
            out = []
            parts = self.take("tuplet", y0, y1)
            for t in self.texts:
                if t.used or not t.t.isdigit() or not y0 < t.y < y1 or "Arial" in t.font or t.size > 9.5:
                    continue
                near = [p for p in parts if abs(p.y - t.y) < 6]
                a = max((p for p in near if p.x0 < t.x and p.x1 < t.x1), key=lambda p: p.x1, default=None)
                b = min((p for p in near if p.x1 > t.x and p.x0 > t.x0), key=lambda p: p.x0, default=None)
                if a and b:
                    a.used = b.used = t.used = True
                    out.append((a.x0 - 2.5, b.x1 + 2.5, int(t.t)))
            return out

        beats = self.sys.beats
        for x0, x1, n in spans(self.bot, self.bot + 40):
            for b in beats:
                if x0 <= b.x <= x1 and not b.grace:
                    b.tuplet = n
        if self.jy is None:
            return
        for x0, x1, n in spans(-1e9, self.top - 4):
            for bar in self.sys.bars:
                for d in bar.digits:
                    if x0 <= d.x <= x1 and not d.grace:
                        d.length *= F(TUPLET.get(n, n), n)


# ---- 跨拍、跨行的记号


class _Linker:
    """延音线、连奏弧、滑音、推弦：要看前后拍，所以整首读完再连"""

    def __init__(self, readers: list[_SystemReader]) -> None:
        self.readers = readers
        self.beats = [b for r in readers for b in r.sys.beats if not b.rest]
        self.index = {id(b): i for i, b in enumerate(self.beats)}
        self.bar_of = {id(b): bar for r in readers for bar in r.sys.bars for b in bar.beats}
        self.slurred: dict[int, set[int]] = defaultdict(set)  # 拍 i 到 i+1 之间有弧，弧贴着哪根弦

    def link(self) -> None:
        for r in self.readers:
            self._arcs(r)
        for r in self.readers:
            self._slides(r)
            self._letters(r)
            self._ranges(r)
            self._beat_marks(r)
        for r in self.readers:
            self._bends(r)

    def _neighbours(self, r: _SystemReader, s: Shape) -> tuple[int | None, int | None]:
        here = [b for b in r.sys.beats if not b.rest]
        if not here:
            return None, None
        first, last = self.index[id(here[0])], self.index[id(here[-1])]
        a = max((self.index[id(b)] for b in here if b.x <= s.x0 + 3), default=first - 1 if first else None)
        b = min((self.index[id(b)] for b in here if b.x >= s.x1 - 3 and (a is None or self.index[id(b)] > a)), default=last + 1 if last + 1 < len(self.beats) else None)
        return a, b

    def _arcs(self, r: _SystemReader) -> None:
        for s in sorted(r.take("arc", r.top - 14, r.bot + 16), key=lambda s: s.x0):
            if r.jy is not None and s.y < r.jy + 12:
                continue
            a, b = self._neighbours(r, s)
            if a is None or b is None:
                s.used = True
                continue
            crossing = s.x0 < min((q.x for q in r.sys.beats if not q.rest), default=0) - 3
            y = (s.pts[1] if crossing else s.pts[0])[1]
            pos = (y - r.top) / GAP
            s.used = True
            src, dst = self.beats[a], self.beats[b]
            hidden = all(n.tie and n.x0 == n.x1 for n in dst.notes)
            if hidden and src.notes:  # 目标不印数字，只可能是延音；弧贴着弦线，或在数字外侧 0.8 格
                side = 1 if s.y0 > y - 0.5 else -1
                free = [n for n in src.notes if not dst.on(n.string)] or src.notes
                string = min((min(abs(pos - n.string), abs(pos - n.string - 0.8 * side)), n.string) for n in free)[1]
                note = src.on(string)
                if not dst.on(string):
                    dst.notes.append(Note(string, note.fret, dst.x, dst.x, tie=True, dead=note.dead))
            elif (again := self._held_paren(src, dst, pos)) is not None or abs(pos - round(pos)) < 0.2:
                string = round(pos) if again is None else again  # 端点正好在弦线上，或指向括号里的同一个音：延音线
                note, target = src.on(string), dst.on(string)
                if note is None:
                    continue
                if target is None:
                    dst.notes.append(Note(string, note.fret, dst.x, dst.x, tie=True, dead=note.dead))
                elif target.fret == note.fret:
                    target.tie = True
            else:
                string = round(pos + (0.3 if s.y0 < y - 0.5 else -0.3))
                for i in range(a, b):
                    self.slurred[i].add(string)

    @staticmethod
    def _held_paren(src: Beat, dst: Beat, pos: float) -> int | None:
        same = [n.string for n in dst.notes if n.paren and not n.tie and abs(n.string - pos) < 1 and (m := src.on(n.string)) and m.fret == n.fret]
        return min(same, key=lambda s: abs(s - pos), default=None)

    def _slides(self, r: _SystemReader) -> None:
        here = [b for b in r.sys.beats if b.notes and not b.rest]
        for s in r.take("slide", -1e9, r.top - 8) if r.jy is not None else []:  # 简谱上重复印的
            s.used = True
        for s in r.take("slide", r.top - 4, r.bot + 4):
            (xa, ya), (xb, yb) = sorted(s.pts)
            string = round(((ya + yb) / 2 - r.top) / GAP)
            up = yb < ya
            left = max(((n, b) for b in here for n in b.notes if n.string == string and n.x1 < xa + 2 and n.x1 > n.x0), key=lambda q: q[0].x1, default=(None, None))
            right = min(((n, b) for b in here for n in b.notes if n.string == string and n.x0 > xb - 2.5 and n.x1 > n.x0), key=lambda q: q[0].x0, default=(None, None))
            dl = xa - left[0].x1 if left[0] else 99
            dr = right[0].x0 - xb if right[0] else 99
            if dl > 8 and dr > 8:
                continue
            s.used = True
            if left[0] and dl < 8:
                i = self.index[id(left[1])]
                nxt = self.beats[i + 1] if i + 1 < len(self.beats) else None
                target = nxt.on(string) if nxt else None
                reaches = dr < 8 or xb > r.sys.bars[-1].x1 - 6
                single = abs(s.w - 4.3) < 0.2 and abs(s.h - 4.3) < 0.2  # 固定大小的斜线是单独的滑入滑出，连两个音的更平
                if target and reaches and not single and (target.fret > left[0].fret) == up and target.fret != left[0].fret:
                    left[0].fx.add("sl" if i in self.slurred else "ss")
                    continue
                if dl <= dr:
                    left[0].fx.add("sou" if up else "sod")
                    continue
            right[0].fx.add("sib" if up else "sia")

    def _letters(self, r: _SystemReader) -> None:
        here = [b for b in r.sys.beats if not b.rest]
        explained: set[int] = set()
        for t in r.texts:
            if t.used or abs(t.size - 6) > 0.4 or t.t not in ("H", "P", "sl."):
                continue
            t.used = True
            i = max((self.index[id(b)] for b in here if b.x < t.x), default=None)
            if i is None or i + 1 >= len(self.beats):
                continue
            a, b = self.beats[i], self.beats[i + 1]
            pairs = [(n, m) for n in a.notes if (m := b.on(n.string)) and m.fret != n.fret and not m.tie and not n.fx & {"sl", "ss"}]
            slide = t.t == "sl."
            if slide and any(n.fx & {"sl", "ss"} for n in a.notes):
                continue
            chosen = [p for p in pairs if p[0].string in self.slurred.get(i, ())] or ([] if slide else pairs[:1])
            for n, _ in chosen:
                n.fx.add("sl" if slide else "h")
            if slide and not chosen:
                continue
            explained.add(i)
            if not chosen:
                self.bar_of[id(a)].notes.append(f"{t.t} 找不到对应的音")
        mine = {self.index[id(b)] for b in here}
        for i in self.slurred:
            if i in mine and i not in explained and not any(n.fx & {"sl", "ss", "h"} for n in self.beats[i].notes):
                self.beats[i].fx.add("slur")

    def _ranges(self, r: _SystemReader) -> None:
        """P.M. 和 let ring：文字 + 虚线，管到虚线结束"""
        for t in r.texts:
            ring = t.t == "let" and any(q.t == "ring" and abs(q.y - t.y) < 1 and 0 < q.x0 - t.x1 < 4 for q in r.texts)
            if t.used or not (t.t == "P.M." or ring) or t.size > 8.6 or t.y > r.top:
                continue
            t.used = True
            x0, end = t.x0, t.x1
            if ring:
                tail = min((q for q in r.texts if q.t == "ring" and abs(q.y - t.y) < 1 and q.x0 > t.x0), key=lambda q: q.x0)
                tail.used, end = True, tail.x1
            text_end = end
            stop = min((q.x0 for q in r.texts if q.t == t.t and abs(q.y - t.y) < 3 and q.x0 > t.x1), default=1e9)
            for s in r.take("range", t.y - 5, t.y + 5):
                if text_end - 2 < s.x0 < min(stop, text_end + 6):
                    s.used, end = True, max(end, s.x1)
            for s in r.take("tick", t.y - 5, t.y + 5):
                if text_end < s.x0 < end + 4:
                    s.used = True
            here = [b for b in r.sys.beats if not b.rest and not b.grace]
            covered = [b for b in here if x0 - 3 < b.x < end + 3] if end > text_end else [b for b in here if b.x > x0 - 3][:1]
            for b in [b for b in r.sys.beats if covered and covered[0].x - 14 < b.x <= covered[-1].x and (b in covered or b.grace)]:
                b.fx.add("lr" if ring else "pm")

    def _beat_marks(self, r: _SystemReader) -> None:
        here = [b for b in r.sys.beats if not b.rest and not b.grace]
        waves = sorted(r.take("vibrato", -1e9, r.bot), key=lambda s: s.x0)
        runs: list[list[Shape]] = []
        for s in waves:
            s.used = True
            if runs and s.x0 - runs[-1][-1].x1 < 1.5 and abs(s.y - runs[-1][-1].y) < 1:
                runs[-1].append(s)
            else:
                runs.append([s])
        for run in runs:
            for b in here:
                if run[0].x0 - 4 < b.x < run[-1].x1 - 5:
                    b.fx.add("v")
        for kind, fx in (("staccato", "st"), ("accent", "ac"), ("tremolo", "tp"), ("fermata", "fermata")):
            for s in r.take(kind, -1e9, r.bot + 22):
                owner = min((b for b in r.sys.beats if not b.grace), key=lambda b: abs(b.x - s.x), default=None)
                if owner and abs(owner.x - s.x) < 5:
                    s.used = True
                    owner.fx.add(f"{fx} {8 * 2 ** ((s.n - 4) // 4)}" if fx == "tp" else fx)
        for kind, up, down in (("brushhead", "bd", "bu"), ("arpeggiohead", "ad", "au")):
            for s in r.take(kind, r.top - 8, r.bot + 8):
                owner = min((b for b in here if b.x > s.x), key=lambda b: b.x, default=None)
                if owner:
                    s.used = True
                    owner.fx.add(up if s.y < (r.top + r.bot) / 2 else down)
                    for q in r.take("arpeggio") + r.take("stem", r.top - 8, r.bot + 8):
                        if abs(q.x - s.x) < 1.5:
                            q.used = True
        for kind in ("trill", "trillwave", "dynamic"):
            for s in r.take(kind):
                s.used = True

    def _bends(self, r: _SystemReader) -> None:
        """推弦曲线：上行到标注的音高，下行回到原音"""
        here = [b for b in r.sys.beats if b.notes and not b.rest]
        heads = r.take("bendhead", -1e9, r.bot)
        labels = [t for t in r.texts if t.t in BEND_TEXT and abs(t.size - 7) < 0.4 and "Times" in t.font and t.y < r.bot]
        curves = r.take("bend", -1e9, r.bot + 4)
        straight = [s for s in r.take("stem", -1e9, r.bot) if any(abs(h.x - s.x) < 1.5 and h.y0 - 1 < s.y1 and s.y0 < h.y1 + 3 for h in heads)]
        for s in sorted(curves + straight, key=lambda s: s.x0):
            (xa, ya), (xb, yb) = sorted(s.pts)
            pre = s.kind == "stem"
            up = pre or yb < ya
            s.used = True
            for h in heads:
                if abs(h.x - xb) < 3 and abs(h.y - (min(ya, yb) if up else yb)) < 6:
                    h.used = True
            value = 0
            if up:
                label = min(labels, key=lambda t: abs(t.x - xb) + abs(t.y - min(ya, yb)), default=None)
                if label is None or abs(label.x - xb) > 9:
                    continue
                label.used, value = True, BEND_TEXT[label.t]
            before = [b for b in here if b.x <= xa + 3]
            if up:
                pool = [(n, b) for b in before[-3:] for n in b.notes]
                note = min(pool, key=lambda q: abs(q[1].x - xa) / 10 + abs(r.top + q[0].string * GAP - ya) * (0 if pre else 1), default=(None, None))[0]
            else:
                note = self._bent_before(before)
                if note is None and before:
                    note = max(before[-1].notes, key=lambda n: n.tie)
            if note is None:
                continue
            if not note.bend:
                carried = self._held(note, before) if note.tie else 0
                note.bend = [value] if pre else [carried]
            if not pre:
                note.bend.append(value)
        for s in r.take("hold", -1e9, r.bot):
            s.used = True

    def _bent_before(self, before: list[Beat]) -> Note | None:
        """下行曲线属于最后一个还推着的音（可能是它的延音）"""
        for b in reversed(before[-6:]):
            for n in b.notes:
                if n.bend and n.bend[-1] > 0:
                    last = n
                    for c in before[before.index(b) + 1 :]:
                        m = c.on(n.string)
                        if m is None or not m.tie:
                            break
                        last = m
                    return last
        return None

    @staticmethod
    def _held(note: Note, before: list[Beat]) -> int:
        for b in reversed(before):
            n = b.on(note.string)
            if n and n is not note and n.bend:
                return n.bend[-1]
        return 0


# ---- 整首


def _words(texts: Iterable[Text]) -> str:
    """拼回一行字：原来有空隙的地方才留空格"""
    out, end = "", None
    for t in texts:
        out += (" " if end is not None and t.x0 - end > t.size * 0.12 else "") + t.t
        end = t.x1
    return out


def _header(score: PdfScore, texts: list[Text], top: float) -> None:
    head = [t for t in texts if t.y < top]
    by = next((t for t in head if t.t == "Tabbed"), None)
    if by:
        row = sorted((t for t in head if abs(t.y - by.y) < 4 and t.x0 > by.x0), key=lambda t: t.x0)
        score.tab = _words(t for t in row if t.t != "by")
        for t in [by, *row]:
            t.used = True
    head = [t for t in head if t.y < top - 60]

    def text(size: float, bold: bool | None = None) -> str:
        hit = [t for t in head if abs(t.size - size) < 0.6 and not t.used and (bold is None or ("-75" in t.font or "Bold" in t.font) == bold)]
        first = min((t.y for t in hit), default=0)
        row = sorted((t for t in hit if t.y < first + size * 0.7), key=lambda t: t.x0)  # 中西文字体混排时高度略有出入
        for t in row:
            t.used = True
        return _words(row)

    score.title = text(max((t.size for t in head), default=25))
    score.artist = text(12, bold=True)
    score.subtitle = text(12)
    if not score.artist:
        score.artist, score.subtitle = score.subtitle, text(12)


def _annotations(score: PdfScore, r: _SystemReader, floor: float) -> None:
    """谱行上方的文字：速度、段落、变调夹、房子、歌词"""
    sys = r.sys
    line = lambda t: sorted((q for q in r.texts if abs(q.y - t.y) < 2.5 and q.x0 > t.x1 - 1), key=lambda q: q.x0)
    for t in r.texts:
        if t.used or t.y > r.bot:
            continue
        if t.t == "=" and t.size > 9:
            value = next(iter(line(t)), None)
            note = next((s for s in r.shapes if s.kind == "quarter" and 0 < t.x0 - s.x1 < 9 and abs(s.y - t.y) < 9), None)
            if value and note and re.fullmatch(r"\d+(\.\d+)?", value.t):
                dotted = any(s.kind in ("staccato", "aug") and s.x0 > note.x0 and s.x1 < t.x0 + 1 and abs(s.y - t.y) < 6 for s in r.shapes)
                t.used = value.used = note.used = True
                bar = sys.bars[0] if note.x0 < sys.bars[0].x0 + 60 else r.bar_at(note.x0 + 8)
                bar.tempo = float(value.t) * (1.5 if dotted else 1)
        elif t.t == "Capo.":
            for q in line(t):
                q.used = True
                if q.t.isdigit():
                    score.capo = int(q.t)
            t.used = True
    for s in r.take("box", floor, r.top):
        s.used = True
        marker = [t for t in r.texts if s.x0 - 1 < t.x < s.x1 + 1 and s.y0 - 2 < t.y < s.y1 + 2 and not t.used]
        name = [t for t in line(marker[-1]) if t not in marker and t.size > 9.3 and not t.used] if marker else []
        for t in marker + name:
            t.used = True
        starts = min(sys.bars, key=lambda b: abs(b.x0 - s.x0))
        starts.section = (_words(marker), _words(name))
    loose = [t for t in r.texts if not t.used and abs(t.size - 10) < 0.3 and floor < t.y < r.top and (r.jy is None or t.y < r.jy - 8)]
    if loose and not any(b.section for b in sys.bars):
        for t in loose:
            t.used = True
        min(sys.bars, key=lambda b: abs(b.x0 - loose[0].x0)).section = ("", _words(sorted(loose, key=lambda t: t.x0)))
    for t in r.texts:  # 房子：1. 2. 或 1.2.
        if not t.used and abs(t.size - 9) < 0.3 and re.fullmatch(r"(\d\.)+", t.t) and t.y < r.top:
            t.used = True
            first = r.bar_at(t.x)
            first.endings = [int(c) for c in t.t if c.isdigit()]
            span = max((s.x1 for s in r.shapes if s.kind == "hline" and abs(s.y - t.y) < 9 and s.x0 < t.x < s.x1), default=first.x1)
            for b in sys.bars:
                if first.x0 < b.x0 < span - 8:
                    b.endings = first.endings
    if r.jy is not None:
        notes = [b for b in sys.beats if not b.grace]
        for t in r.texts:
            if t.used or not 5.7 < t.size < 9.4 or not r.jy + 6 < t.y < r.top or t.x < sys.left or not notes:
                continue
            if t.t in ("H", "P", "sl.", "T", "S", "P.M.", "let", "ring") or t.t in BEND_TEXT or t.t.isdigit():
                continue
            step = (t.x1 - t.x0) / len(t.t)
            pieces = [(t.t, t.x)] if t.t.isascii() else [(c, t.x0 + step * (i + 0.5)) for i, c in enumerate(t.t)]
            for piece, x in pieces:
                owner = min(notes, key=lambda b: abs(b.x - x))
                if abs(owner.x - x) < 14:
                    owner.lyric += piece if not owner.lyric or not piece.isascii() else f" {piece}"
            t.used = True


def _check(score: PdfScore) -> None:
    offsets: dict[tuple | None, Counter] = defaultdict(Counter)
    pending: list[tuple[Bar, set[int], tuple | None]] = []
    key = None
    for bar in score.bars:
        key = bar.key or key
        beats, digits = bar.beats, bar.digits
        if not beats or "full" in beats[0].fx:  # 空小节、整小节休止
            continue
        total = sum((b.length for b in beats), F(0))
        want = F(bar.meter[0] * 4, bar.meter[1])
        written = sum((d.length for d in digits if not d.grace), F(0))
        if total != want and not (digits and written == total):  # 两种谱一致时是原谱没写满
            bar.notes.append("时值加起来不等于拍号")
        for b in beats:
            if not b.rest and not b.notes and not b.slash:
                bar.notes.append("有符干但没有音")
            for n in b.notes:
                if n.paren and not n.tie:
                    n.fx.add("g")
        if not digits:
            continue
        if [b.grace for b in beats] != [d.grace for d in digits]:
            bar.notes.append("六线谱和简谱的音数不同")
            continue
        for b, d in zip(beats, digits):
            if not b.grace and b.length != d.length:
                bar.notes.append("六线谱和简谱的时值不同")
            if b.rest != (d.n == 0):
                bar.notes.append("六线谱和简谱的休止不同")
            elif d.n > 0 and b.notes and not any(n.dead or n.harmonic for n in b.notes):
                # 简谱写的是和弦里的某一个音，常和六线谱差八度，所以只比音名
                diffs = {(OPEN[n.string] + n.fret - DEGREE[d.n] - d.accidental) % 12 for n in b.notes if 0 <= n.string < 6}
                offsets[key].update(diffs)
                pending.append((bar, diffs, key))
    for bar, diffs, k in pending:
        if offsets[k].most_common(1)[0][0] not in diffs:
            bar.notes.append("六线谱和简谱的音高不同")


def read_pdf(data: bytes) -> PdfScore:
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as e:
        raise PdfScoreError("打不开这个 PDF") from e
    if doc.needs_pass:
        raise PdfScoreError("这个 PDF 有密码")
    score = PdfScore()
    tracks: list[list[_SystemReader]] = []
    for page in doc:
        content = _read_page(page)
        if content is None:
            continue
        texts, shapes, systems = content
        if not tracks:
            score.electric = any(re.match(r"(od|dist|el)\.guit", t.t) for t in texts)
            _header(score, texts, systems[0].top)
            sizes = [s for s in shapes if s.kind == "swing"]
            if sizes:
                score.swing = "triplet-8th" if any(s.n == 21 for s in sizes) else "triplet-16th"
        floor = 0.0
        for i, (track, sys) in enumerate(_by_track(texts, shapes, systems)):
            ceiling = sys.bottom + 28 if i + 1 < len(systems) else 1e9
            mine = lambda y, a=floor, b=ceiling: a <= y < b
            while len(tracks) <= track:
                tracks.append([])
                if track:
                    score.others.append(PdfScore(electric=score.electric, swing=score.swing))
            readers = tracks[track]
            meter, first = (readers[-1].meter, readers[-1].sys.bars[-1].number + 1) if readers else ((4, 4), 1)
            r = _SystemReader(sys, [t for t in texts if mine(t.y)], [s for s in shapes if mine(s.y)], meter, first)
            r.read()
            _annotations([score, *score.others][track], r, floor)
            readers.append(r)
            floor = ceiling
    if not tracks:
        raise PdfScoreError("没有找到六线谱。只支持 Guitar Pro 导出的 PDF，扫描件和图片不行")
    for part, readers in zip([score, *score.others], tracks, strict=True):
        _finish(part, readers)
    if any(len(o.bars) != len(score.bars) for o in score.others):
        raise PdfScoreError("各条轨的小节数对不上，这份合谱的排版不认识")
    return score


def _by_track(texts: list[Text], shapes: list[Shape], systems: list[System]) -> list[tuple[int, System]]:
    """合谱里同时演奏的几行由行首的长竖线连着，从上到下是第 0、1… 轨。只印一次的小节号和小节线给每行补一份"""
    out: list[tuple[int, System]] = []
    group: list[System] = []
    tall = [s for s in shapes if s.kind == "vline" and s.h > 10 * GAP]
    for sys in systems:
        joined = group and any(s.y0 < group[0].top + 2 and s.y1 > sys.bottom - 2 for s in tall)
        group = [*group, sys] if joined else [sys]
        out.append((len(group) - 1, sys))
        if joined:
            head = group[0].top
            texts += [Text(t.t, t.font, t.size, t.x0, t.x1, sys.top - 8) for t in texts if abs(t.size - 6) < 0.3 and t.t.isdigit() and head - 50 < t.y < head - 4]
    for s in [s for s in shapes if s.kind in ("bar", "thickbar") and s.h > 5 * GAP + 4]:
        shapes.remove(s)
        shapes += [Shape(s.kind, s.x0, y.top, s.x1, y.bottom, s.pts, n=s.n) for y in systems if s.y0 < y.top + 2 and s.y1 > y.bottom - 2]
    return out


def _finish(score: PdfScore, readers: list[_SystemReader]) -> None:
    _Linker(readers).link()
    for r in readers:
        for s in r.shapes:
            if not s.used and s.kind not in ("clef", "swing", "ignore", "arc", "hline", "vline", "quarter", "bignumber", "stem") and s.y < r.bot + 22:
                r.bar_at(s.x).notes.append({"unknown": "有不认识的符号", "simile": "有小节反复记号", "coda": "有跳转记号", "segno": "有跳转记号"}.get(s.kind, "有没用上的符号"))
        score.bars += r.sys.bars
    _expand_rests(score)
    _check(score)


def _expand_rests(score: PdfScore) -> None:
    out: list[Bar] = []
    for i, bar in enumerate(score.bars):
        out.append(bar)
        if not bar.multirest:
            continue
        after = score.bars[i + 1].number if i + 1 < len(score.bars) else bar.number + 1
        bar.beats, bar.digits = [Beat(0, rest=True)], []
        bar.beats[0].fx.add("full")
        for number in range(bar.number + 1, after):
            rest = Beat(0, rest=True)
            rest.fx.add("full")
            out.append(Bar(number, 0, 0, bar.meter, [rest]))
    score.bars = out


# ---- 写成 alphaTex


def _quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _note_tex(n: Note, beat: Beat) -> str:
    fx = sorted(n.fx) + [k for k in ("pm", "lr", "v", "st", "ac") if k in beat.fx]
    if n.tie:
        fx.append("t")
    if n.harmonic:
        fx.append("nh")
    if any(n.bend):
        points = n.bend if len(n.bend) > 1 else n.bend * 2
        fx.append(f"b ({' '.join(map(str, points))})")
    return f"{'x' if n.dead else n.fret}.{n.string + 1}" + (f"{{{' '.join(fx)}}}" if fx else "")


def _beat_tex(b: Beat) -> str:
    fx = ["d", "dd"][b.dots - 1 : b.dots] if b.dots else []
    if b.grace:
        fx.append("gr")
    if b.tuplet:
        fx.append(f"tu {b.tuplet}")
    fx += [k for k in b.fx if k.split()[0] in ("tp", "bu", "bd", "au", "ad", "fermata")]
    if b.lyric:
        fx.append(f"lyrics {_quote(b.lyric)}")
    fx = [("fermata (medium)" if k == "fermata" else k) for k in fx]
    notes = [_note_tex(n, b) for n in sorted(b.notes, key=lambda n: n.string)]
    body = "r" if b.rest or not notes else notes[0] if len(notes) == 1 else f"({' '.join(notes)})"
    return f"{body}.{16 if b.grace else b.dur}" + (f"{{{' '.join(fx)}}}" if fx else "")


def _full_rest(meter: tuple[int, int]) -> str:
    left, out = F(meter[0], meter[1]), []
    for d in (1, 2, 4, 8, 16, 32):
        while left >= F(1, d):
            out.append(f"r.{d}")
            left -= F(1, d)
    return " ".join(out)


def to_alphatex(score: PdfScore) -> str:
    head = [f"\\{k} {_quote(v)}" for k, v in (("title", score.title), ("subtitle", score.subtitle), ("artist", score.artist), ("tab", score.tab)) if v]
    head.append(f"\\tempo {score.bars[0].tempo or 120:g}")
    tracks = [score, *score.others]
    names = [f"Guitar {i + 1}" for i in range(len(tracks))] if score.others else ["Guitar"]
    return "\n".join([*head, *(_track_tex(t, name, i == 0) for i, (t, name) in enumerate(zip(tracks, names, strict=True)))]) + "\n"


def _track_tex(score: PdfScore, name: str, first: bool) -> str:
    """整首共用的记号（拍号、速度、反复……）只写在第一轨"""
    head = [f'\\track "{name}" "guit."', "\\staff {tabs}", f"\\instrument {29 if score.electric else 25}", "\\tuning (E4 B3 G3 D3 A2 E2)"]
    if score.capo:
        head.append(f"\\capo {score.capo}")
    bars, meter = [], None
    for i, bar in enumerate(score.bars):
        meta = []
        if first and bar.meter != meter:
            meta.append(f"\\ts {bar.meter[0]} {bar.meter[1]}")
            meter = bar.meter
        if first and i == 0 and score.swing:
            meta.append(f"\\tf {score.swing}")
        if bar.key:
            tonic = bar.key[0] + {1: "#", -1: "b", 0: ""}[bar.key[1]]
            meta.append(f"\\ks {tonic}minor" if tonic[0].islower() else f"\\ks {tonic}")
        if first and bar.tempo and i:
            meta.append(f"\\tempo {bar.tempo:g}")
        if first and bar.section:
            meta.append(f"\\section {_quote(bar.section[0])} {_quote(bar.section[1])}")
        if first and bar.repeat_open:
            meta.append("\\ro")
        if first and bar.repeat_close:
            meta.append("\\rc 2")
        if first and bar.endings:
            meta.append(f"\\ae ({' '.join(map(str, bar.endings))})")
        whole = len(bar.beats) == 1 and bar.beats[0].rest and "full" in bar.beats[0].fx
        body = _full_rest(bar.meter) if whole or not bar.beats else " ".join(_beat_tex(b) for b in bar.beats)
        bars.append(" ".join([*meta, body]))
    return "\n".join(head) + "\n" + " |\n".join(bars)
