"""把 POP909 的 MIDI 渲染成带标准答案的测试音频。

每首歌输出到 data/testset/<id>/：
  mix.wav      全部乐器混音
  melody.wav   只有主旋律（用来单独测旋律转写）
  accomp.wav   除主旋律外的伴奏
  gt.json      标准答案：节拍、强拍、调性、和弦、主旋律音符

POP909 只有 MELODY / BRIDGE / PIANO 三轨，这里按和弦标注补一条贝斯、按节拍标注补一套鼓，
让混音更像真实的流行歌。
"""

import argparse
import json
import random
import subprocess
from pathlib import Path

import pretty_midi as pm

ROOT = Path(__file__).resolve().parents[1]
POP909 = ROOT / "data/POP909-Dataset-master/POP909"
OUT = ROOT / "data/testset"
FLUIDSYNTH = next((ROOT / "tools/fluidsynth").rglob("fluidsynth.exe"))
SOUNDFONT = ROOT / "tools/GeneralUser-GS-main/GeneralUser-GS.sf2"

PITCH_CLASS = {"C": 0, "C#": 1, "Db": 1, "D": 2, "D#": 3, "Eb": 3, "E": 4, "F": 5, "F#": 6,
               "Gb": 6, "G": 7, "G#": 8, "Ab": 8, "A": 9, "A#": 10, "Bb": 10, "B": 11, "Cb": 11}

MELODY_PROGRAMS = [73, 71, 65, 56, 80]  # 长笛、单簧管、中音萨克斯、小号、方波合成
BRIDGE_PROGRAMS = [48, 4, 49]  # 弦乐、电钢、慢弦乐
PIANO_PROGRAMS = [0, 1, 4]


def read_beats(song: Path) -> tuple[list[float], list[float]]:
    beats, downbeats = [], []
    for line in (song / "beat_midi.txt").read_text().splitlines():
        t, _, down = map(float, line.split())
        beats.append(t)
        if down == 1.0:
            downbeats.append(t)
    return beats, downbeats


def read_chords(song: Path) -> list[tuple[float, float, str]]:
    chords = []
    for line in (song / "chord_midi.txt").read_text().splitlines():
        start, end, label = line.split("\t")
        chords.append((float(start), float(end), label))
    return chords


def read_key(song: Path) -> str:
    """取持续最久的调作为全曲主调。"""
    spans: dict[str, float] = {}
    for line in (song / "key_audio.txt").read_text().splitlines():
        start, end, label = line.split("\t")
        spans[label] = spans.get(label, 0.0) + float(end) - float(start)
    return max(spans, key=lambda k: spans[k])


def bass_track(chords, beats) -> pm.Instrument:
    bass = pm.Instrument(program=33, name="BASS")
    for start, end, label in chords:
        if label == "N":
            continue
        root = label.split(":")[0].split("/")[0]
        pitch = 36 + PITCH_CLASS[root]
        if pitch > 45:
            pitch -= 12
        # 每拍一个根音，长音符会被切成八分附点的律动
        for t in [b for b in beats if start - 1e-3 <= b < end - 1e-3]:
            nxt = min([b for b in beats if b > t + 1e-3] or [end])
            bass.notes.append(pm.Note(90, pitch, t, t + (nxt - t) * 0.85))
    return bass


def drum_track(beats, downbeats) -> pm.Instrument:
    drums = pm.Instrument(program=0, is_drum=True, name="DRUMS")
    down = set(round(d, 4) for d in downbeats)
    beat_in_bar = 0
    for i, t in enumerate(beats):
        if round(t, 4) in down:
            beat_in_bar = 0
        nxt = beats[i + 1] if i + 1 < len(beats) else t + (t - beats[i - 1])
        half = (nxt - t) / 2
        drums.notes.append(pm.Note(100 if beat_in_bar % 2 == 0 else 70, 42, t, t + 0.05))
        drums.notes.append(pm.Note(60, 42, t + half, t + half + 0.05))
        if beat_in_bar % 2 == 0:
            drums.notes.append(pm.Note(110, 36, t, t + 0.1))
        else:
            drums.notes.append(pm.Note(100, 38, t, t + 0.1))
        beat_in_bar += 1
    return drums


def render(midi: pm.PrettyMIDI, path: Path) -> None:
    mid_path = path.with_suffix(".mid")
    midi.write(str(mid_path))
    subprocess.run([str(FLUIDSYNTH), "-ni", "-q", "-g", "0.6", "-r", "44100", "-F", str(path),
                    str(SOUNDFONT), str(mid_path)], check=True, capture_output=True)
    mid_path.unlink()


def build(song_id: str, rng: random.Random) -> None:
    song = POP909 / song_id
    out = OUT / song_id
    out.mkdir(parents=True, exist_ok=True)
    src = pm.PrettyMIDI(str(song / f"{song_id}.mid"))
    beats, downbeats = read_beats(song)
    chords = read_chords(song)

    tracks = {inst.name: inst for inst in src.instruments}
    melody = tracks["MELODY"]
    melody.program = rng.choice(MELODY_PROGRAMS)
    tracks["BRIDGE"].program = rng.choice(BRIDGE_PROGRAMS)
    tracks["PIANO"].program = rng.choice(PIANO_PROGRAMS)
    for note in tracks["BRIDGE"].notes:
        note.velocity = int(note.velocity * 0.7)
    accomp = [tracks["BRIDGE"], tracks["PIANO"], bass_track(chords, beats), drum_track(beats, downbeats)]

    tempo = 60.0 / ((beats[-1] - beats[0]) / (len(beats) - 1))
    for name, insts in {"mix": [melody, *accomp], "melody": [melody], "accomp": accomp}.items():
        midi = pm.PrettyMIDI(initial_tempo=tempo)
        midi.instruments.extend(insts)
        render(midi, out / f"{name}.wav")

    gt = {
        "id": song_id,
        "tempo": tempo,
        "beats": beats,
        "downbeats": downbeats,
        "key": read_key(song),
        "chords": chords,
        "melody": [[n.start, n.end, n.pitch] for n in sorted(melody.notes, key=lambda n: n.start)],
        "melody_program": melody.program,
    }
    (out / "gt.json").write_text(json.dumps(gt, indent=1))
    print(song_id, gt["key"], f"{tempo:.1f}bpm", pm.program_to_instrument_name(melody.program))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("-n", type=int, default=12, help="随机抽多少首")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("ids", nargs="*")
    args = parser.parse_args()
    rng = random.Random(args.seed)
    ids = args.ids or sorted(rng.sample(sorted(p.name for p in POP909.iterdir() if p.is_dir()), args.n))
    for song_id in ids:
        build(song_id, rng)


if __name__ == "__main__":
    main()
