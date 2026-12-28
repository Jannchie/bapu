import json

import numpy as np

from bapu import check, poly


def _curve(*sung: tuple[float, float, float], seconds: float = 4) -> check.Curve:
    """sung 里的 (起, 止, 音高) 有声音，其余安静"""
    n = round(seconds / check.FRAME)
    midi, conf, db = np.full(n, 40.0), np.zeros(n), np.full(n, -90.0)
    for a, b, p in sung:
        i, j = round(a / check.FRAME), round(b / check.FRAME)
        midi[i:j], conf[i:j], db[i:j] = p, 0.95, -12
    return check.Curve(midi, conf, db)


def _post(*played: tuple[float, float, int], seconds: float = 4) -> poly.Posteriors:
    times = np.arange(0, seconds, 0.0116)
    note, onset = np.full((len(times), 88), 0.05), np.full((len(times), 88), 0.05)
    for a, b, p in played:
        i, j = np.searchsorted(times, (a, b))
        note[i:j, p - poly.LOWEST] = 0.9
        onset[i:i + 3, p - poly.LOWEST] = 0.9
    return poly.Posteriors(note, onset, np.empty(0), times)


SUNG = ((0.5, 1.0, 64), (1.0, 1.5, 67), (2.0, 3.0, 62))


def test_line_matches():
    issues, right = check.check_line(SUNG, _curve(*SUNG), 4)
    assert issues == [] and right == 1


def test_line_wrong_missing_and_silent():
    written = [(0.5, 1.0, 64), (1.0, 1.5, 65), (3.2, 3.8, 62)]
    issues, right = check.check_line(written, _curve(*SUNG), 4)
    assert {(x.kind, x.wrote, tuple(x.heard)) for x in issues} == {("wrong", 65, (67,)), ("missing", None, (62,)), ("silent", 62, ())}
    assert right < 0.5


def test_line_ignores_what_is_after_the_score():
    assert check.check_line(SUNG[:2], _curve(*SUNG), 1.6)[0] == []


def test_poly_reports_the_note_that_sounded_instead():
    played = [(0.5, 1, 72), (1, 1.5, 69), (1.5, 2, 65)]
    written = [(0.5, 1, 69), (1, 1.5, 69), (1.5, 2, 65)]
    issues, _ = check.check_poly(written, _post(*played), alone=False)
    assert [(x.kind, x.start, x.wrote, x.heard) for x in issues] == [("wrong", 0.5, 69, [72])]


def test_poly_reports_missing_notes_only_when_alone():
    played = [(0.5, 1, 60), (2, 2.6, 66)]
    written = played[:1]
    assert check.check_poly(written, _post(*played), alone=False)[0] == []
    assert [x.kind for x in check.check_poly(written, _post(*played), alone=True)[0]] == ["missing"]


def test_bars_need_a_wrong_note_or_enough_silence():
    issues = [check.Issue("missing", 0.5, 0.7, None, [60]), check.Issue("missing", 1.9, 3.0, None, [62]), check.Issue("wrong", 6.5, 6.6, 60, [61])]
    bars = check.by_bar(issues, [0, 2, 4, 6, 8], [4] * 4)
    assert [b["bar"] for b in bars] == [1, 2, 4]
    assert bars[2]["issues"][0]["beat"] == 2


def test_report_can_be_written_as_json():
    line, _ = check.check_line([(0.5, 1.0, 65)], _curve(*SUNG), 4)
    chord, _ = check.check_poly([(0.5, 1, 69)], _post((0.5, 1, 72), (2, 2.6, 66)), alone=True)
    assert {x.kind for x in chord} == {"wrong", "missing"}
    json.dumps(check.by_bar(line + chord, [0, 2, 4], [4, 4]))
