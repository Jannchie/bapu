"""任务目录 out/jobs/<id>/：meta.json 记着源文件和选项。服务和放进播放器曲库都要读，这里不带模型依赖。"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
JOBS = ROOT / "out" / "jobs"
MIDI = {".mid", ".midi"}
GUITAR_PRO = {".gp", ".gp3", ".gp4", ".gp5", ".gpx"}
SCORES = {".pdf", *GUITAR_PRO}


def read_meta(d: Path) -> dict:
    p = d / "meta.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def kind_of(meta: dict) -> str:
    """曲库里的三种东西：audio 要扒谱的录音，midi，score 现成的吉他谱（PDF、Guitar Pro，不经过转写）"""
    suffix = Path(meta.get("filename", "")).suffix.lower()
    return "midi" if suffix in MIDI else "score" if suffix in SCORES else "audio"


def audio_dir(d: Path) -> Path | None:
    """原曲录音在哪个任务里：自己，或给 MIDI 关联的。没有就是 None"""
    meta = read_meta(d)
    if kind_of(meta) != "midi":
        return d
    ref = meta.get("audio_job", "")
    if not ref.isalnum():
        return None
    target = d.parent / ref
    info = read_meta(target)
    if not info or kind_of(info) != "audio" or not (target / info["filename"]).is_file():
        return None
    return target


def find_job(name: str) -> Path:
    """命令行里写的任务：id 或目录。没有就报错退出"""
    job = JOBS / name if (JOBS / name).is_dir() else Path(name)
    if not (job / "raw.json").is_file():
        sys.exit(f"没有这个任务，或者还没扒完：{name}")
    return job
