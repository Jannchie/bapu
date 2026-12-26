import argparse
import sys
import time
from pathlib import Path

from .pipeline import Options, run


def main() -> None:
    parser = argparse.ArgumentParser(prog="bapu", description="扒谱：音频或 MIDI → 主旋律 / 吉他谱 / MIDI / 简谱 / 五线谱")
    parser.add_argument("audio")
    parser.add_argument("-o", "--out", help="输出目录，默认 out/<文件名>")
    parser.add_argument("--tempo", type=float, default=1.0, choices=[0.5, 1.0, 2.0], help="速度倍数修正")
    parser.add_argument("--bpm", type=float, default=None, help="指定速度（BPM），优先于 --tempo")
    parser.add_argument("--meter", type=int, help="每小节拍数")
    parser.add_argument("--shift", type=int, default=0, help="小节线后移几拍")
    parser.add_argument("--key", help="指定调，如 Eb、F#m")
    parser.add_argument("--title")
    parser.add_argument("--melody-source", default="", help="声部 ID 或从 1 开始的非鼓轨序号")
    parser.add_argument("--melody-mode", choices=["smooth", "highest"], default="smooth")
    parser.add_argument("--octave", type=int, choices=range(-2, 3), default=0)
    parser.add_argument("--max-fret", type=int, choices=range(5, 23), default=22)
    parser.add_argument("--fewer-shifts", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--fewer-skips", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--redo", action="store_true", help="忽略缓存重新跑模型")
    args = parser.parse_args()

    src = Path(args.audio)
    out = Path(args.out) if args.out else Path("out") / src.stem
    if args.redo and (out / "raw.json").exists():
        (out / "raw.json").unlink()
    t0 = time.time()

    def progress(stage: str, frac: float) -> None:
        print(f"[{time.time() - t0:6.1f}s] {frac * 100:5.1f}% {stage}", file=sys.stderr)

    opts = Options(tempo_factor=args.tempo, bpm=args.bpm, beats_per_bar=args.meter, bar_shift=args.shift,
                   key_override=args.key, title=args.title or "", melody_source=args.melody_source,
                   melody_mode=args.melody_mode, octave=args.octave, max_fret=args.max_fret,
                   fewer_shifts=args.fewer_shifts, fewer_skips=args.fewer_skips)
    result = run(src, out, opts, progress)
    k = result["key"]
    print(f"调性 {k['name']}（置信度 {k['confidence']:.2f}）  速度 {result['tempo']:.1f} BPM  "
          f"{result['grid']['beats_per_bar']}/4  {len(result['bars'])} 小节  输出 → {out}")


if __name__ == "__main__":
    main()
