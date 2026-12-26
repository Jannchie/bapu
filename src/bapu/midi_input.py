"""Import synchronous Standard MIDI Files without running audio models."""

from collections import defaultdict, deque
from hashlib import sha256
from math import ceil
from pathlib import Path

import mido
import numpy as np

from .notes import Note


def read_midi(path: Path, version: int) -> dict:
    try:
        mid = mido.MidiFile(path, charset="latin1")
    except (EOFError, OSError, ValueError) as exc:
        raise ValueError("无法读取 MIDI，请检查文件格式") from exc
    ppq = mid.ticks_per_beat
    if mid.type == 2 or ppq <= 0:
        raise ValueError("仅支持使用 PPQ 的 MIDI 0 / 1 型文件")
    events = []
    names = {}
    for index, track in enumerate(mid.tracks):
        tick = 0
        name = track.name.encode("latin1").decode("utf-8", errors="replace")
        names[index] = " ".join(name.split())
        for msg in track:
            tick += msg.time
            events.append((tick, index, msg))
    events.sort(key=lambda e: e[0])
    if not events or events[-1][0] > 100_000 * ppq:
        raise ValueError("MIDI 为空或过长")
    times = [0.0]
    meters = {0: 4}
    tempo = 500000
    last = 0
    seconds = 0.0
    programs = defaultdict(int)
    active = defaultdict(deque)
    parts = defaultdict(list)
    specs = {}
    order = {}

    for tick, index, msg in events:
        unit = tempo / (ppq * 1e6)
        while len(times) * ppq <= tick:
            times.append(seconds + (len(times) * ppq - last) * unit)
        seconds += (tick - last) * unit
        last = tick
        if msg.type == "set_tempo":
            tempo = max(msg.tempo, 1)
        elif msg.type == "time_signature":
            meters[round(tick / ppq)] = max(
                1, round(msg.numerator * 4 / msg.denominator)
            )
        elif msg.type == "program_change":
            programs[index, msg.channel] = msg.program
        elif msg.type in {"note_on", "note_off"}:
            channel = msg.channel
            program = programs[index, channel]
            ident = f"m{index}c{channel}p{program}"
            queue = active[index, channel, msg.note]
            if msg.type == "note_on" and msg.velocity:
                label = names[index] or f"轨道 {index + 1}"
                order[ident] = (index, channel, program)
                specs[ident] = {
                    "id": ident,
                    "label": f"{label} · {channel + 1}",
                    "program": program,
                    "channel": channel,
                }
                note = Note(seconds, seconds, msg.note, msg.velocity)
                parts[ident].append(note)
                queue.append(note)
            elif queue:
                queue.popleft().offset = seconds
    for queue in active.values():
        for note in queue:
            note.offset = seconds
    if not parts or not seconds:
        raise ValueError("MIDI 中没有可用音符")
    starts = []
    changes = sorted(meters)
    count = ceil(last / ppq)
    for i, start in enumerate(changes):
        if start >= count:
            break
        stop = min(count, changes[i + 1]) if i + 1 < len(changes) else count
        starts.extend(range(start, stop, meters[start]))
    count = starts[-1] + meters[max(k for k in changes if k <= starts[-1])]
    while len(times) <= count:
        times.append(seconds + (len(times) * ppq - last) * tempo / (ppq * 1e6))
    return {
        "midi_hash": sha256(path.read_bytes()).hexdigest(),
        "version": version,
        "source": str(path),
        "duration": seconds,
        "tuning": 0.0,
        "raw_beats": times,
        "raw_downbeats": [times[i] for i in starts],
        "bar_starts": starts,
        "meter": meters[0],
        "stems": [],
        "midi_tracks": [specs[k] for k in sorted(specs, key=order.__getitem__)],
        "detail": {},
        "parts": {
            k: [n.to_dict() for n in v if n.duration > 0] for k, v in parts.items()
        },
    }


def extract(notes: list[Note], mode: str, octave: int, max_fret: int) -> list[Note]:
    """Track a prominent voice over onset clusters, keeping the input untouched."""
    groups: list[list[Note]] = []
    for n in sorted(notes, key=lambda item: item.onset):
        if n.duration <= 0:
            continue
        if not groups or n.onset - groups[-1][0].onset > min(
            0.045, groups[-1][0].duration / 2
        ):
            groups.append([])
        groups[-1].append(n)
    if not groups:
        return []
    path: list[np.ndarray] = []
    prior = np.array([])
    cost = np.array([])
    for group in groups:
        pitches = np.array([n.pitch for n in group])
        strength = np.array([n.velocity / 48 + min(n.duration, 0.6) * 2 for n in group])
        current = (pitches.max() - pitches) * 0.14 - strength
        if mode == "highest":
            current = -pitches.astype(float)
        if len(prior) and mode != "highest":
            jumps = abs(pitches[:, None] - prior)
            transitions = cost + np.minimum(jumps, 16) * 0.18
            path.append(transitions.argmin(axis=1))
            current += transitions.min(axis=1)
        elif len(prior):
            path.append(np.full(len(group), cost.argmin()))
        cost, prior = current, pitches
    index = int(cost.argmin())
    selected: list[Note] = []
    for i in reversed(range(len(groups))):
        n = groups[i][index]
        if i:
            index = int(path[i - 1][index])
        selected.append(n)
    result: list[Note] = []
    for n in reversed(selected):
        if result and result[-1].offset > n.onset:
            previous = result[-1]
            if (
                previous.pitch > n.pitch + (0 if mode == "highest" else 5)
                and previous.offset >= n.offset
            ):
                continue
            previous.offset = n.onset
        result.append(Note(n.onset, n.offset, n.pitch, n.velocity))
    for note in result:
        pitch = note.pitch + octave * 12
        while pitch > 64 + max_fret:
            pitch -= 12
        while pitch < 40:
            pitch += 12
        note.pitch = pitch
    return result
