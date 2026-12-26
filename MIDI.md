# MIDI and lead guitar

Drop a Standard MIDI File (.mid or .midi) into the library. Type 0 and type 1 files with PPQ timing are supported. MIDI import bypasses audio transcription. The first nonempty pitched track is selected initially. Channel 10 is percussion and is excluded from melody extraction.

Open **主旋律与吉他谱** for an imported file or an existing audio job. Pick a source part, voice selection method, octave offset and maximum fret. The smooth mode favors strong, sustained notes and smaller melodic leaps. The highest mode favors the upper note at each attack. Both modes produce a single line. Check the result against the original when the accompaniment crosses the melody.

Use **少换把** to increase the cost of changing hand position and **少跳弦** to penalize skipping strings. The fret ceiling is a hard limit. Notes outside the playable range are moved by octaves. The score, guitar preview and quantized melody MIDI share this arrangement.

Select **主音** to hear the arrangement or **MIDI** for the source parts. Preview instruments approximate General MIDI sounds. The notation grid represents meter in quarter-note units. For example, 6/8 is displayed as 3/4. The imported performance retains its original timing in the unedited full MIDI download, including controller events and tempo changes. The quantized melody download contains the arranged notes only.

## Compare a MIDI arrangement with a recording

Import the audio file into the library and wait for analysis. Open the MIDI job and select that recording under **原曲**. The link is stored with the MIDI job. Switching between the original, stems, backing, MIDI, guitar and comparison presets keeps the current playhead. The two files need a common time origin. Linking does not stretch audio or infer an offset.

Double-click a mixer channel to solo it. A single click toggles it in the mix. The download menu includes the linked recording's available stems. Removing the link leaves both source files intact.

## CLI

Use the part ID for audio jobs or a one-based pitched track number for MIDI jobs.

~~~sh
uv run bapu song.mid --melody-source 1 --melody-mode smooth --octave -1 --max-fret 15
uv run bapu song.wav --melody-source piano --melody-mode highest --no-fewer-skips
~~~

Use separate output directories with -o for different inputs sharing a file stem. Run the regression tests with `uv run pytest tests`.
