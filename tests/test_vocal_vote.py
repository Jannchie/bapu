from bapu.vocal import vote


def test_phrase_found_by_one_pass_is_kept():
    first = [[0.0, 0.4, 64.0], [0.5, 0.9, 66.0]]
    second = [[0.01, 0.4, 64.0], [0.5, 0.9, 66.0], [2.0, 3.0, 71.0]]
    assert [n[2] for n in vote([first, second])] == [64, 66, 71]


def test_majority_pitch_wins_and_result_is_monophonic():
    notes = vote([[[0.0, 1.0, 64.0]], [[0.02, 1.0, 64.0]], [[0.0, 1.0, 76.0]], [[0.9, 1.5, 67.0]]])
    assert [n[2] for n in notes] == [64, 67]
    assert notes[0][1] <= notes[1][0]


def test_no_notes():
    assert vote([[], []]) == []
