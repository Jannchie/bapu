"""把扒谱的结果和收集的吉他谱放进播放器的曲库（player/）。播放器不认识这边的任何东西，只读曲库里的文件。

曲库里每首歌一个文件夹，名字是 id，里面的 song.json：
  title       曲名
  collection  放在哪个文件夹里，用 / 分层；空的在最上面
  added       什么时候加的（毫秒），最近的排在前面
  score       谱，Guitar Pro 或 alphaTex 文件。有短名是 solo 的轨（扒谱排出的主音吉他）时默认打开它
  warnings    [{bar, text}] 转换时没通过核对的小节
  audio       [{id, label, file, …}] 能跟着谱放的录音，和谱怎么对上有两种写法，都没有就是没对齐：
              offset、scale：谱上第 t 秒在录音的 offset + t × scale 秒
              beats：录音忽快忽慢时，按演奏顺序每个小节各拍的起点（秒），每小节最后多一个终点
  made_from   谱是从哪一版 PDF、用哪一版转换程序转来的，没变就不重转。播放器不看
  removed     在播放器里删掉了，不再放回去
文件路径相对这个文件夹，也可以是绝对路径（谱和录音留在原处，不拷贝）。同一首再放一次就是更新。
"""

import argparse
import hashlib
import json
from functools import cache
from pathlib import Path

from . import pdf_score
from .jobs import GUITAR_PRO, JOBS, ROOT, audio_dir, read_meta
from .pdf_score import PdfScoreError, read_pdf, to_alphatex

LIBRARY = ROOT / "out" / "library"
SCORE = "score.alphatex"


def beat_times(analysis: dict) -> list[list[float]]:
    """每小节各拍的起点（秒），最后多一个小节的终点。拍点对不上小节时小节内按匀速"""
    bars, grid = analysis["bars"], analysis["grid"]["beats"]
    out = []
    for i, bar in enumerate(bars):
        start, n = bar["time"], bar["beats"]
        end = max(start, bars[i + 1]["time"] if i + 1 < len(bars) else analysis["duration"])
        times = [start, *grid[bar["start_beat"] + 1:bar["start_beat"] + n], end]
        if len(times) != n + 1 or times != sorted(times):
            times = [start + (end - start) * k / n for k in range(n + 1)]
        out.append([round(t, 4) for t in times])
    return out


def _recording(job: Path, analysis: dict) -> list[dict]:
    """原曲：扒的那条录音，或给 MIDI 关联的"""
    source = audio_dir(job)
    path = source and (source / read_meta(source)["filename"]).resolve()
    if not path or not path.is_file():
        return []
    return [{"id": "source", "label": "原曲", "file": path.as_posix(), "beats": beat_times(analysis)}]


@cache
def _reader() -> str:
    return hashlib.sha1(Path(pdf_score.__file__).read_bytes()).hexdigest()[:12]


def song_of(job: Path, known: dict) -> tuple[dict, str | None] | None:
    """一个任务对应的 song.json 和要写的 alphaTex（谱留在原处或没变时没有）。known 是曲库里现在的。还没扒完的是 None"""
    meta = read_meta(job)
    source = job / meta["filename"]
    song = {"title": meta.get("title") or source.stem, "collection": meta.get("collection", ""),
            "added": known.get("added", int(job.stat().st_mtime * 1000)), "score": SCORE, "warnings": [], "audio": meta.get("audio", [])}
    suffix = source.suffix.lower()
    if suffix in GUITAR_PRO:
        return {**song, "score": source.resolve().as_posix()}, None
    if suffix == ".pdf":
        stat = source.stat()
        song["made_from"] = f"{stat.st_size}-{stat.st_mtime_ns}-{_reader()}"
        if known.get("made_from") == song["made_from"]:
            return {**song, "warnings": known["warnings"]}, None
        pdf = read_pdf(source.read_bytes())
        return {**song, "warnings": pdf.warnings}, to_alphatex(pdf)
    if not (job / "analysis.json").is_file():
        return None
    analysis = json.loads((job / "analysis.json").read_text(encoding="utf-8"))
    if not analysis.get("alphatex"):
        return None
    return {**song, "audio": _recording(job, analysis)}, analysis["alphatex"]


def _write(path: Path, text: str) -> bool:
    """内容没变就不动"""
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(text, encoding="utf-8", newline="\n")
    temp.replace(path)
    return True


def publish(job: Path, library: Path, *, restore: bool = False) -> str:
    """放进曲库，返回结果：added、updated、same、removed（在播放器里删过，restore 时放回去）、skipped（没有谱）"""
    target = library / job.name / "song.json"
    known = json.loads(target.read_text(encoding="utf-8")) if target.is_file() else {}
    if known.get("removed") and not restore:
        return "removed"
    made = song_of(job, known)
    if made is None:
        return "skipped"
    song, tex = made
    changed = tex is not None and _write(target.with_name(SCORE), tex)
    changed |= _write(target, json.dumps(song, ensure_ascii=False, indent=1) + "\n")
    return "added" if not known else "updated" if changed else "same"


def main() -> None:
    parser = argparse.ArgumentParser(prog="bapu-publish", description="把扒好的歌和收集的吉他谱放进播放器的曲库")
    parser.add_argument("ids", nargs="*", help="任务 id，不写就是全部。写明的在播放器里删过也放回去")
    parser.add_argument("--jobs", type=Path, default=JOBS)
    parser.add_argument("--library", type=Path, default=LIBRARY)
    args = parser.parse_args()
    jobs = [args.jobs / i for i in args.ids] or sorted(p.parent for p in args.jobs.glob("*/meta.json"))
    count: dict[str, int] = {}
    for job in jobs:
        try:
            result = publish(job, args.library, restore=bool(args.ids))
        except (OSError, PdfScoreError) as e:
            result = "failed"
            print(f"{job.name}：{e}")
        count[result] = count.get(result, 0) + 1
    labels = {"added": "新加", "updated": "更新", "same": "没变", "removed": "在播放器里删过", "skipped": "没有谱", "failed": "失败"}
    print("，".join(f"{labels[k]} {n}" for k, n in count.items()) or "没有任务")


if __name__ == "__main__":
    main()
