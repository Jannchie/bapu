"""乐理小工具：按调号拼写音名、简谱级数、和弦级数。"""

from .chords import Chord
from .key import MAJOR_NAMES, Key

LETTERS = "CDEFGAB"
LETTER_PC = [0, 2, 4, 5, 7, 9, 11]

# 关系大调主音 → 调号中升降号的个数（正为升，负为降）
KEY_FIFTHS = {0: 0, 7: 1, 2: 2, 9: 3, 4: 4, 11: 5, 6: -6, 1: -5, 8: -4, 3: -3, 10: -2, 5: -1}

# 相对大调主音的半音数 → (简谱数字, 升降)
_DEGREES = {0: (1, ""), 1: (1, "#"), 2: (2, ""), 3: (3, "b"), 4: (3, ""), 5: (4, ""), 6: (4, "#"),
            7: (5, ""), 8: (5, "#"), 9: (6, ""), 10: (7, "b"), 11: (7, "")}
# 和弦根音用降号更常见（bVII、bIII、bVI）
_CHORD_DEGREES = {0: "1", 1: "b2", 2: "2", 3: "b3", 4: "3", 5: "4", 6: "#4", 7: "5", 8: "b6", 9: "6", 10: "b7", 11: "7"}


def fifths(key: Key) -> int:
    return KEY_FIFTHS[key.major_tonic]


def _spell_degree(pitch: int, key: Key, degree: int) -> tuple[str, int]:
    """按级数拼写：先由主音字母数出第 degree 级的字母，再补升降号。G 大调的 b6 级是 Eb，不是 D#。"""
    tonic_letter = LETTERS.index(MAJOR_NAMES[key.major_tonic][0])
    letter = (tonic_letter + degree - 1) % 7
    diff = (pitch - LETTER_PC[letter] + 6) % 12 - 6
    acc = "#" * diff if diff > 0 else "b" * -diff
    return LETTERS[letter] + acc, (pitch - diff) // 12 - 1


def spell(pitch: int, key: Key) -> tuple[str, int]:
    """旋律音拼写，返回 (音名, 八度)，例如 (C#, 4)。调外音按简谱习惯：#1 b3 #4 #5 b7。"""
    degree, _ = _DEGREES[(pitch - key.major_tonic) % 12]
    return _spell_degree(pitch, key, degree)


def spell_chord_root(pc: int, key: Key) -> str:
    """和弦根音拼写：调外根音按 b2 b3 #4 b6 b7。"""
    degree = int(_CHORD_DEGREES[(pc - key.major_tonic) % 12].lstrip("#b"))
    return _spell_degree(pc + 60, key, degree)[0]


def jianpu_degree(pitch: int, key: Key, ref_octave: int = 4) -> tuple[int, str, int]:
    """返回 (数字 1-7, 升降号, 八度点数)。点数正为高音点、负为低音点。

    ref_octave：“1”在哪个八度不加点（默认 C4 所在的八度）。
    """
    tonic = key.major_tonic
    rel = pitch - (tonic + 12 * (ref_octave + 1))
    digit, acc = _DEGREES[rel % 12]
    return digit, acc, rel // 12


_SUFFIX = {"maj": "", "min": "m", "7": "7", "maj7": "maj7", "min7": "m7", "sus4": "sus4",
           "sus2": "sus2", "dim": "dim", "aug": "aug"}


def chord_symbol(chord: Chord, key: Key) -> str:
    """按调号拼写的和弦名，如 G 大调里写 C#m 而不是 Dbm。"""
    if chord.root is None:
        return "N.C."
    s = spell_chord_root(chord.root, key) + _SUFFIX[chord.quality]
    if chord.bass is not None and chord.bass != chord.root:
        s += "/" + spell_chord_root(chord.bass, key)
    return s


def chord_degree(chord: Chord, key: Key) -> str:
    """级数写法，如 1、6m、4maj7、5/7。以关系大调为基准（与简谱一致）。"""
    if chord.root is None:
        return "N.C."
    tonic = key.major_tonic
    root = _CHORD_DEGREES[(chord.root - tonic) % 12]
    s = root + _SUFFIX[chord.quality]
    if chord.bass is not None and chord.bass != chord.root:
        s += "/" + _CHORD_DEGREES[(chord.bass - tonic) % 12]
    return s


def choose_ref_octave(pitches: list[int], key: Key) -> int:
    """挑一个让大部分音不带点的参考八度（简谱惯例是尽量少加点）。"""
    if not pitches:
        return 4
    best, best_cost = 4, float("inf")
    for ref in (2, 3, 4, 5):
        cost = sum(abs(jianpu_degree(p, key, ref)[2]) for p in pitches)
        if cost < best_cost:
            best, best_cost = ref, cost
    return best
