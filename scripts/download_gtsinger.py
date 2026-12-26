"""下载 GTSinger（NeurIPS 2024，CC BY-NC-SA 4.0）的日文、中文部分到 data/GTSinger/：每句的 wav 和 json。

json 里逐字有起止时间、音素对齐和音符（音高、起止），用来评测“歌词边界辅助人声切分”（scripts/eval_lyrics.py）。
全量（日文 + 中文）约 14 GB，用不着：去掉朗读组（Paired_Speech_Group），每位歌手按固定种子抽 --per-speaker 句
（默认 120，四位歌手共约 0.6 GB）。已下载的文件跳过。

用法：uv run python scripts/download_gtsinger.py [--langs Japanese Chinese] [--per-speaker 120]
"""

import argparse
import json
import random
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/GTSinger"
REPO = "https://huggingface.co/datasets/AaronZ345/GTSinger"
API = "https://huggingface.co/api/datasets/AaronZ345/GTSinger/tree/main"
SPEAKERS = {
    "Japanese": ["JA-Soprano-1", "JA-Tenor-1"],
    "Chinese": ["ZH-Alto-1", "ZH-Tenor-1"],
}


def _get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as r:
        return r.read()


def list_files(path: str) -> list[str]:
    """path 下全部文件（HF 的 tree 接口分页，跟着 Link 头翻页）。"""
    out, url = [], f"{API}/{urllib.parse.quote(path)}?recursive=true"
    while url:
        with urllib.request.urlopen(url, timeout=120) as r:
            out += [x["path"] for x in json.loads(r.read()) if x["type"] == "file"]
            link = r.headers.get("Link") or ""
        url = link.split(";")[0].strip("<> ") if 'rel="next"' in link else ""
    return out


def fetch(path: str) -> None:
    dst = DATA / path
    if dst.exists():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".part")
    tmp.write_bytes(_get(f"{REPO}/resolve/main/{urllib.parse.quote(path)}"))
    tmp.replace(dst)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--langs", nargs="*", default=list(SPEAKERS))
    parser.add_argument("--per-speaker", type=int, default=120)
    args = parser.parse_args()
    files = []
    for lang in args.langs:
        for spk in SPEAKERS[lang]:
            wavs = sorted(p for p in list_files(f"{lang}/{spk}")
                          if p.endswith(".wav") and "/Paired_Speech_Group/" not in p)
            for w in random.Random(0).sample(wavs, min(args.per_speaker, len(wavs))):
                files += [w, w[:-4] + ".json"]
    # 评测只用这次抽中的句子（目录里可能还有别的）
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / "manifest.txt").write_text("\n".join(f[:-4] for f in files[::2]), encoding="utf-8")
    print(f"{len(files)} 个文件")
    with ThreadPoolExecutor(8) as ex:
        for i, _ in enumerate(ex.map(fetch, files)):
            if i % 200 == 0:
                print(i, flush=True)
    print("完成")


if __name__ == "__main__":
    main()
