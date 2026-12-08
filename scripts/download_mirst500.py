"""下载 MIR-ST500 人声转写数据集：标注来自作者仓库，音频按链接从 YouTube 下载。

MIR-ST500 是 500 首流行歌的主唱音符标注（[onset, offset, MIDI 音高]），#1–400 训练集，#401–500 测试集。
只公开标注和 YouTube 链接，音频要自己下载；部分视频已失效，失败的 id 记在 failed.txt。

输出：
  data/MIR-ST500/MIR-ST500_corrected.json   标注
  data/MIR-ST500/MIR-ST500_link.json        链接
  data/MIR-ST500/audio/<id>.opus            音频。YouTube 的 opus 流直接转封装成 ogg，不重新编码
                                            （librosa 1.0 只用 soundfile 读，读不了 webm / m4a）

用法：
  uv run python scripts/download_mirst500.py                 # 测试集 401–500
  uv run python scripts/download_mirst500.py --ids 401-420   # 只下前 20 首
  uv run python scripts/download_mirst500.py --ids all -j 8
已下载的会跳过，可以反复运行续传。
"""

import argparse
import json
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import yt_dlp

ROOT = Path(__file__).resolve().parents[1] / "data/MIR-ST500"
AUDIO = ROOT / "audio"
REPO = "https://raw.githubusercontent.com/york135/singing_transcription_ICASSP2021/HEAD/MIR-ST500_20210206"
FILES = ("MIR-ST500_corrected.json", "MIR-ST500_link.json")


def fetch_annotations() -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        path = ROOT / name
        if not path.exists():
            print(f"下载 {name}")
            urllib.request.urlretrieve(f"{REPO}/{name}", path)


def parse_ids(spec: str) -> list[int]:
    if spec == "all":
        return list(range(1, 501))
    if spec == "test":
        return list(range(401, 501))
    ids: list[int] = []
    for part in spec.split(","):
        a, _, b = part.partition("-")
        ids.extend(range(int(a), int(b or a) + 1))
    return ids


def existing(song_id: int) -> Path | None:
    path = AUDIO / f"{song_id}.opus"
    return path if path.exists() else None


def download(song_id: int, url: str) -> tuple[int, str | None]:
    """返回 (id, 错误信息)；成功时错误为 None。"""
    if existing(song_id):
        return song_id, None
    opts = {
        "format": "bestaudio[acodec=opus]/bestaudio/best",
        "outtmpl": str(AUDIO / f"{song_id}.%(ext)s"),
        # 源已是 opus 时只转封装；不是 opus（少数只有 aac 的视频）才转码
        "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "opus"}],
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "retries": 3,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:  # type: ignore[arg-type]
            ydl.download([url])
    except Exception as e:  # noqa: BLE001
        return song_id, str(e).splitlines()[0][:120]
    return song_id, None if existing(song_id) else "下载后找不到文件"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ids", default="test", help="test（401–500，默认）/ all / 如 401-420,450")
    parser.add_argument("-j", "--jobs", type=int, default=4, help="并发数")
    args = parser.parse_args()

    fetch_annotations()
    links: dict[str, str] = json.loads((ROOT / "MIR-ST500_link.json").read_text(encoding="utf-8"))
    AUDIO.mkdir(parents=True, exist_ok=True)
    ids = [i for i in parse_ids(args.ids) if str(i) in links]

    ok, failed = 0, {}
    with ThreadPoolExecutor(args.jobs) as pool:
        futures = [pool.submit(download, i, links[str(i)]) for i in ids]
        for n, fut in enumerate(as_completed(futures), 1):
            song_id, err = fut.result()
            if err:
                failed[song_id] = err
                print(f"[{n}/{len(ids)}] {song_id} 失败：{err}", flush=True)
            else:
                ok += 1
                print(f"[{n}/{len(ids)}] {song_id} OK", flush=True)

    fail_path = ROOT / "failed.txt"
    if failed:
        fail_path.write_text("".join(f"{i}\t{links[str(i)]}\t{e}\n" for i, e in sorted(failed.items())), encoding="utf-8")
    elif fail_path.exists():
        fail_path.unlink()
    print(f"\n完成：{ok} 首可用，{len(failed)} 首失败" + (f"（见 {fail_path}）" if failed else ""))


if __name__ == "__main__":
    main()
