"""Exercise imported MIDI and the derived guitar arrangement."""

from pathlib import Path

import mido
import pytest

from bapu import pipeline, tab
from bapu.midi_input import extract, read_midi
from bapu.notes import Note


def example(path: Path, kind: int) -> None:
    mid = mido.MidiFile(type=kind, ticks_per_beat=480)
    conductor = mid.add_track()
    conductor.append(mido.MetaMessage("time_signature", numerator=3, denominator=4))
    conductor.append(mido.MetaMessage("set_tempo", tempo=500000))
    keys = mid.add_track("Keys") if kind else conductor
    keys.append(mido.Message("program_change", program=2))
    for pitch in (48, 84):
        keys.append(mido.Message("note_on", note=pitch, velocity=100))
    keys.append(mido.Message("note_on", channel=9, note=36))
    keys.append(mido.Message("note_off", channel=9, note=36, time=120))
    keys.append(mido.MetaMessage("set_tempo", tempo=750000, time=360))
    keys.append(mido.Message("note_on", note=84, velocity=0, time=480))
    keys.append(mido.Message("note_off", note=48))
    mid.save(path)


@pytest.mark.parametrize("kind", [0, 1])
def test_import_export(tmp_path: Path, kind: int) -> None:
    src = tmp_path / "input.midi"
    example(src, kind)
    raw = pipeline.load_or_transcribe(src, tmp_path)
    assert raw["raw_beats"][:3] == [0, 0.5, 1.25]
    assert len(raw["parts"]) == 2
    assert raw["midi_tracks"][1]["channel"] == 9
    opts = pipeline.Options(melody_mode="highest", max_fret=12)
    result = pipeline.arrange(raw, tmp_path, opts)
    assert result["grid"]["beats_per_bar"] == 3
    assert result["solo_count"] == 1
    assert (tmp_path / "transcription.mid").read_bytes() == src.read_bytes()
    melody = mido.MidiFile(tmp_path / "melody_quantized.mid")
    assert [m.note for m in melody if m.type == "note_on"] == [72]
    assert len(raw["parts"][result["solo_source"]]) == 2
    assert "主音吉他" in result["alphatex"]


def test_held_voice_and_jump() -> None:
    notes = [Note(0, 1, 72), Note(0.2, 0.4, 48), Note(1, 2, 75)]
    assert extract(notes, "smooth", 0, 22) == [notes[0], notes[2]]
    assert notes[0].offset == 1
    assert extract([], "highest", 0, 22) == []


def test_fret_cap() -> None:
    events = [tab.TabEvent(i, i + 1, (n,)) for i, n in enumerate(range(40, 77))]
    tab.assign_fingering(events, tab.GUITAR, max_fret=12, skip_weight=1)
    assert len(events) == 37
    for event in events:
        ((string, fret),) = event.fingering
        assert 0 <= fret <= 12
        assert tab.GUITAR[string - 1] + fret == event.pitches[0]


def test_invalid_midi(tmp_path: Path) -> None:
    path = tmp_path / "broken.mid"
    path.write_bytes(b"MThd")
    with pytest.raises(ValueError):
        read_midi(path, 1)


def test_manual_string_pin(tmp_path: Path) -> None:
    src = tmp_path / "solo.mid"
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track()
    for pitch in [67, 69, 70, 72, 67]:
        track.append(mido.Message("note_on", note=pitch, velocity=90))
        track.append(mido.Message("note_off", note=pitch, time=240))
    mid.save(src)
    raw = pipeline.load_or_transcribe(src, tmp_path)
    opts = pipeline.Options(max_fret=14)
    initial = pipeline.arrange(raw, tmp_path, opts, exports=False)
    first, *_, last = initial["positions"]
    assert first["id"] != last["id"]
    opts.string_overrides = {first["id"]: 2, last["id"]: 3}
    pinned = pipeline.arrange(raw, tmp_path, opts, exports=False)
    assert pinned["positions"][0]["fret"] == 8
    assert pinned["positions"][-1]["fret"] == 12
    assert [p["fixed"] for p in pinned["positions"]] == [True, False, False, False, True]
    assert "8.2." in pinned["alphatex"]
    assert "12.3." in pinned["alphatex"]
    assert pinned["bars"] == initial["bars"]
    opts.max_fret = 10
    limited = pipeline.arrange(raw, tmp_path, opts, exports=False)
    assert not limited["positions"][-1]["fixed"]
    assert limited["positions"][-1]["fret"] <= 10
    opts.max_fret = 14
    opts.string_overrides.clear()
    assert pipeline.arrange(raw, tmp_path, opts, exports=False) == initial
