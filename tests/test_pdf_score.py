"""画一行和 Guitar Pro 导出格式相同的六线谱，再读回来。"""

import pymupdf
import pytest

from bapu.pdf_score import GAP, PdfScoreError, read_pdf, to_alphatex

TOP = 200.0
BOTTOM = TOP + 5 * GAP


def line(page: pymupdf.Page, a: tuple, b: tuple, width: float) -> None:
    page.draw_line(a, b, width=width)


def draw(frets: list[tuple[int, int, float]], stems: list[float], bars: tuple[float, ...] = (300,)) -> bytes:
    """frets: (弦, 品, x)；stems: 符干的 x，每根都是四分音符"""
    doc = pymupdf.open()
    page = doc.new_page()
    for i in range(6):
        line(page, (40, TOP + i * GAP), (300, TOP + i * GAP), 0.2)
    for i, x in enumerate(bars):
        page.draw_rect((x, TOP, x + 0.7, BOTTOM), color=None, fill=(0, 0, 0))
        page.insert_text((45 + i * 120, TOP - 10), str(i + 1), fontsize=6, fontname="tiro")
    for string, fret, x in frets:
        page.insert_text((x - 2, TOP + string * GAP + 2.5), str(fret), fontsize=7, fontname="helv")
    for x in stems:
        line(page, (x, TOP + 3 * GAP), (x, BOTTOM + 16), 0.4)
    return doc.tobytes()


def body(data: bytes) -> str:
    return to_alphatex(read_pdf(data)).splitlines()[-1]


def test_reads_strings_frets_and_rhythm() -> None:
    data = draw([(1, 5, 80), (2, 7, 130), (2, 9, 180), (3, 7, 180), (0, 3, 230)], [80, 130, 180, 230])
    assert read_pdf(data).warnings == []
    assert body(data).endswith("5.2.4 7.3.4 (9.3 7.4).4 3.1.4")


def test_warns_when_bar_is_short() -> None:
    data = draw([(1, 5, 80), (2, 7, 130)], [80, 130])
    assert read_pdf(data).warnings == [{"bar": 1, "text": "时值加起来不等于拍号"}]


def test_rejects_other_files() -> None:
    doc = pymupdf.open()
    doc.new_page()
    with pytest.raises(PdfScoreError):
        read_pdf(doc.tobytes())
    with pytest.raises(PdfScoreError):
        read_pdf(b"nope")
