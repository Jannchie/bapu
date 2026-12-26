"""本地 Web 服务：上传音频 → 后台扒谱 → 前端查看、试听、修正、下载。"""

import hashlib
import io
import json
import shutil
import threading
import traceback
import zipfile
from dataclasses import asdict
from functools import lru_cache
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .pdf_score import PdfScore, PdfScoreError, read_pdf, to_alphatex
from .pipeline import (
    ACCOMPANIMENT,
    EXPORTS,
    MELODY,
    Options,
    PartSpec,
    align_lyrics,
    arrange,
    ensure_export,
    load_or_transcribe,
    load_raw,
    raw_parts,
    read_alignment,
    read_edits,
    read_lyrics,
    save_lyrics,
    set_edit,
    source_specs,
)
from .separate import MIX_STEMS, STEM_LABELS

ROOT = Path(__file__).resolve().parents[2]
JOBS = ROOT / "out" / "jobs"
WEB_DIST = ROOT / "web" / "dist"

app = FastAPI(title="bapu")
_lock = threading.Lock()  # GPU 一次只跑一个任务
_arrange_lock = threading.Lock()  # 编排和补导出文件一次只做一件，文件才和选项对得上
_status: dict[str, dict] = {}
_lyrics_status: dict[str, dict] = {}  # 正在对齐 / 对齐出错的歌词；对齐完的看缓存文件


def _job_dir(job_id: str) -> Path:
    d = JOBS / job_id
    if not d.is_dir() or not job_id.isalnum():
        raise HTTPException(404, "任务不存在")
    return d


def _meta(d: Path) -> dict:
    p = d / "meta.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


@lru_cache(maxsize=4096)
def _cached_meta(path: str, mtime_ns: int, size: int) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _listed_meta(d: Path) -> dict:
    """列曲库用：几百首的 meta 每次全读一遍太慢，文件没变就用上次读的。只读，别改返回的 dict"""
    p = d / "meta.json"
    try:
        st = p.stat()
    except FileNotFoundError:
        return {}
    return _cached_meta(str(p), st.st_mtime_ns, st.st_size)


def _save_meta(d: Path, meta: dict) -> None:
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


def _options(meta: dict) -> Options:
    options = Options(**meta.get("options", {}), title=meta.get("title", ""))
    options.string_overrides = meta.get("string_overrides", options.string_overrides)
    return options


def _options_json(o: Options) -> dict:
    """存进 meta.json、给前端的编排选项：全部字段带默认值，标题另存"""
    return {k: v for k, v in asdict(o).items() if k != "title"}


def _need_raw(d: Path) -> None:
    if not (d / "raw.json").exists():
        raise HTTPException(404, "还没分析完")


def _raw(d: Path) -> dict:
    """模型结果，手改过的声部已经换进去"""
    _need_raw(d)
    return load_raw(d)


def _run(job_id: str) -> None:
    d = JOBS / job_id
    meta = _meta(d)
    src = d / meta["filename"]

    def progress(stage: str, frac: float) -> None:
        _status[job_id] = {"state": "running", "stage": stage, "progress": frac}

    try:
        _status[job_id] = {"state": "queued", "stage": "排队中", "progress": 0}
        with _lock:
            raw = load_or_transcribe(src, d, progress)
            if read_lyrics(d).strip() and read_alignment(d) is None:  # 重新分离过，主唱变了
                progress("对齐歌词", 0.96)
                align_lyrics(d)
                raw = load_raw(d)
        progress("编排导出", 0.97)
        with _arrange_lock:
            arrange(raw, d, _options(_meta(d)))
        _status[job_id] = {"state": "done", "stage": "完成", "progress": 1}
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        _status[job_id] = {"state": "error", "stage": str(e), "progress": 0}


@app.post("/api/jobs")
def create_job(file: UploadFile) -> dict:
    data = file.file.read()
    job_id = hashlib.sha1(data).hexdigest()[:12]
    d = JOBS / job_id
    name = Path(file.filename or "audio").name
    kind = _kind({"filename": name})
    if kind == "midi" and not data.startswith(b"MThd"):
        raise HTTPException(422, "无效的 MIDI 文件")
    if kind == "score":
        _check_score(name, data)
        if not _meta(d):
            d.mkdir(parents=True, exist_ok=True)
            (d / name).write_bytes(data)
            _save_meta(d, {"filename": name, "title": Path(name).stem})
    elif not (d / "analysis.json").exists():
        d.mkdir(parents=True, exist_ok=True)
        stored = "input.mid" if kind == "midi" else name
        (d / stored).write_bytes(data)
        _save_meta(d, {"filename": stored, "title": Path(name).stem, "options": {}})
        threading.Thread(target=_run, args=(job_id,), daemon=True).start()
    return {"id": job_id}


SCORE_SUFFIXES = {".pdf", ".gp", ".gp3", ".gp4", ".gp5", ".gpx"}


def _kind(meta: dict) -> str:
    """曲库里的三种东西：audio 要扒谱的录音，midi，score 现成的吉他谱（PDF、Guitar Pro，不经过转写）"""
    suffix = Path(meta.get("filename", "")).suffix.lower()
    return "midi" if suffix in {".mid", ".midi"} else "score" if suffix in SCORE_SUFFIXES else "audio"


def _read_pdf(data: bytes) -> PdfScore:
    try:
        return read_pdf(data)
    except PdfScoreError as exc:
        raise HTTPException(422, str(exc)) from exc


def _check_score(name: str, data: bytes) -> None:
    """读不了的谱不收进曲库"""
    suffix = Path(name).suffix.lower()
    if suffix == ".pdf":
        _read_pdf(data)
    elif suffix == ".gp":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                locked = not z.read("Content/score.gpif").lstrip(b"\xef\xbb\xbf \r\n").startswith(b"<")
        except (zipfile.BadZipFile, KeyError) as exc:
            raise HTTPException(422, "不是 Guitar Pro 文件") from exc
        if locked:
            raise HTTPException(422, "作者给它加了密码锁，乐谱内容是加密的。用 Guitar Pro 打开，解锁后另存一份再拖进来")


def _score_job(job_id: str) -> tuple[dict, Path]:
    """吉他谱的 meta 和谱文件。filename 是绝对路径时（批量导入的）谱留在原处，没有拷进曲库"""
    d = _job_dir(job_id)
    meta = _meta(d)
    if _kind(meta) != "score":
        raise HTTPException(404, "不是吉他谱")
    path = d / meta["filename"]
    if not path.is_file():
        raise HTTPException(404, f"找不到谱文件：{path}")
    return meta, path


@app.get("/api/jobs/{job_id}/score")
def score(job_id: str) -> dict:
    """吉他谱。PDF 每次打开都重新读（0.1 秒），识别改进后旧谱跟着变好；Guitar Pro 文件由前端读，tex 为空。

    audio：能跟着谱放的录音（演奏示范、伴奏）。谱上第 t 秒在录音的 offset + t × scale 秒；offset 为 null 是没对齐
    """
    meta, path = _score_job(job_id)
    pdf = _read_pdf(path.read_bytes()) if path.suffix.lower() == ".pdf" else None
    audio = [{k: a[k] for k in ("id", "label", "offset", "scale")} for a in meta.get("audio", [])]
    return {"tex": to_alphatex(pdf) if pdf else None, "warnings": pdf.warnings if pdf else [], "audio": audio}


@app.get("/api/jobs/{job_id}/score/file")
def score_file(job_id: str) -> FileResponse:
    return FileResponse(_score_job(job_id)[1])


@app.get("/api/jobs/{job_id}/score/audio/{audio_id}")
def score_audio(job_id: str, audio_id: str) -> FileResponse:
    meta, _ = _score_job(job_id)
    path = next((Path(a["file"]) for a in meta.get("audio", []) if a["id"] == audio_id), None)
    if path is None or not path.is_file():
        raise HTTPException(404, "找不到录音文件")
    return FileResponse(path)


@app.get("/api/jobs")
def list_jobs() -> list[dict]:
    out = []
    if JOBS.exists():
        for d in sorted(JOBS.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            m = _listed_meta(d)
            if m:
                out.append({"id": d.name, "title": m.get("title"), "kind": _kind(m), "collection": m.get("collection", ""), **_state(d.name, m)})
    return out


def _audio_dir(d: Path) -> Path | None:
    meta = _meta(d)
    if _kind(meta) != "midi":
        return d
    ref = meta.get("audio_job", "")
    if not ref.isalnum():
        return None
    target = JOBS / ref
    info = _meta(target)
    if not info or _kind(info) != "audio" or not (target / info["filename"]).is_file():
        return None
    return target


class AudioLink(BaseModel):
    audio_job: str | None = None


@app.put("/api/jobs/{job_id}/audio")
def link_audio(job_id: str, link: AudioLink) -> dict:
    """Link to an existing recording without copying it or changing its analysis."""
    d = _job_dir(job_id)
    with _arrange_lock:
        meta = _meta(d)
        if _kind(meta) != "midi":
            raise HTTPException(422, "只有 MIDI 任务可以关联原曲")
        if link.audio_job:
            source = _job_dir(link.audio_job)
            if _kind(_meta(source)) != "audio" or _state(source.name, _meta(source))["state"] != "done":
                raise HTTPException(422, "请选择已完成分析的音频")
            meta["audio_job"] = source.name
        else:
            meta.pop("audio_job", None)
        _save_meta(d, meta)
    return job_files(job_id)


def _state(job_id: str, meta: dict) -> dict:
    if job_id in _status:
        return _status[job_id]
    if _kind(meta) == "score" or (JOBS / job_id / "analysis.json").exists():
        return {"state": "done", "stage": "完成", "progress": 1}
    return {"state": "error", "stage": "任务中断，请重新上传", "progress": 0}


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str) -> dict:
    m = _meta(_job_dir(job_id))
    return {"id": job_id, "title": m.get("title"), "kind": _kind(m), "options": _options_json(_options(m)), **_state(job_id, m)}


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str) -> dict:
    d = _job_dir(job_id)
    if _status.get(job_id, {}).get("state") in ("running", "queued"):
        raise HTTPException(409, "任务还在运行")
    shutil.rmtree(d)
    _status.pop(job_id, None)
    return {"ok": True}


@app.get("/api/jobs/{job_id}/analysis")
def analysis(job_id: str) -> FileResponse:
    p = _job_dir(job_id) / "analysis.json"
    if not p.exists():
        raise HTTPException(404, "还没分析完")
    # 重新编排（改歌词等）后前端会再取一次：不加这个，浏览器会按 Last-Modified 启发式缓存，拿到旧的
    return FileResponse(p, media_type="application/json", headers={"Cache-Control": "no-cache"})


@app.get("/api/jobs/{job_id}/parts")
def job_parts(job_id: str) -> JSONResponse:
    """各声部的名字和原始转写（raw.json 里的音符，手改过的用改后的），按 PARTS 的顺序。哪一版见 analysis 的 notes_version。"""
    d = _job_dir(job_id)
    raw = _raw(d)
    notes = raw_parts(raw, _options(_meta(d)))
    edited = read_edits(d)
    return JSONResponse([_part_json(p, notes[p.id], p.id in edited) for p in source_specs(raw) if p.id in notes])


def _part_json(p: PartSpec, notes: list[dict], edited: bool) -> dict:
    return {"id": p.id, "label": p.label, "program": p.program, "drums": p.drums, "melody": p is MELODY, "edited": edited, "notes": notes}


class NoteIn(BaseModel):
    onset: float = Field(ge=0)
    offset: float
    pitch: int = Field(ge=0, le=127)
    velocity: int = Field(80, ge=1, le=127)


def _set_edit(job_id: str, part: str, notes: list[dict] | None) -> JSONResponse:
    """改一个声部的音符（None 为恢复模型结果）再重新编排；返回新的 analysis 和这个声部现在的样子。"""
    d = _job_dir(job_id)
    _need_raw(d)
    with _arrange_lock:
        opts = _options(_meta(d))
        try:
            raw = set_edit(d, part, notes, opts)
        except KeyError:
            raise HTTPException(404, "没有这个声部") from None
        result = arrange(raw, d, opts, exports=False)
        edited = part in read_edits(d)
    spec = next(p for p in source_specs(raw) if p.id == part)
    return JSONResponse({"analysis": result, "part": _part_json(spec, raw_parts(raw, opts)[part], edited)})


@app.put("/api/jobs/{job_id}/parts/{part}")
def edit_part(job_id: str, part: str, notes: list[NoteIn]) -> JSONResponse:
    """用手改后的全部音符代替这个声部的转写结果"""
    return _set_edit(job_id, part, [n.model_dump() for n in notes])


@app.delete("/api/jobs/{job_id}/parts/{part}")
def reset_part(job_id: str, part: str) -> JSONResponse:
    """丢掉这个声部的手改，回到模型结果"""
    return _set_edit(job_id, part, None)


class LyricsIn(BaseModel):
    text: str = Field(max_length=100_000)


def _lyrics_json(job_id: str, d: Path) -> dict:
    """歌词原文、对齐状态（none 没有歌词 / aligning / done / error）和对齐出的逐字时间。"""
    text = read_lyrics(d)
    syl = read_alignment(d)
    if job_id in _lyrics_status:
        state = _lyrics_status[job_id]
    elif syl:
        state = {"state": "done"}
    elif text.strip():  # 有歌词没有对得上的对齐结果：重新分离过主唱，或对齐时服务停了
        state = {"state": "error", "stage": "对齐结果已过期，请重新保存"}
    else:
        state = {"state": "none"}
    return {"text": text, **state, "syllables": [{"text": s.text, "line": s.line, "start": s.start, "end": s.end}
                                                 for s in syl or []]}


@app.get("/api/jobs/{job_id}/lyrics")
def get_lyrics(job_id: str) -> dict:
    return _lyrics_json(job_id, _job_dir(job_id))


def _align_job(job_id: str) -> None:
    d = JOBS / job_id

    def progress(stage: str, frac: float) -> None:
        _lyrics_status[job_id] = {"state": "aligning", "stage": stage, "progress": frac}

    try:
        progress("排队中", 0.0)
        with _lock:
            align_lyrics(d, progress)
        with _arrange_lock:
            arrange(_raw(d), d, _options(_meta(d)), exports=False)
        _lyrics_status.pop(job_id, None)
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        _lyrics_status[job_id] = {"state": "error", "stage": str(e) or type(e).__name__}


@app.put("/api/jobs/{job_id}/lyrics")
def put_lyrics(job_id: str, req: LyricsIn) -> dict:
    """存歌词并在后台对齐到主唱（完成后重新编排：旋律按字边界修正、挂上字；手改过的旋律只挂字）。
    清空歌词时立即重新编排。轮询 GET 看对齐进度。"""
    d = _job_dir(job_id)
    _need_raw(d)
    if _lyrics_status.get(job_id, {}).get("state") == "aligning":
        raise HTTPException(409, "歌词还在对齐")
    if read_lyrics(d) == req.text and read_alignment(d) is not None:
        return _lyrics_json(job_id, d)
    save_lyrics(d, req.text)
    _lyrics_status.pop(job_id, None)
    if req.text.strip():
        _lyrics_status[job_id] = {"state": "aligning", "stage": "排队中", "progress": 0.0}
        threading.Thread(target=_align_job, args=(job_id,), daemon=True).start()
    else:
        with _arrange_lock:
            arrange(_raw(d), d, _options(_meta(d)), exports=False)
    return _lyrics_json(job_id, d)


@app.post("/api/jobs/{job_id}/arrange")
def rearrange(job_id: str, req: Options) -> JSONResponse:
    """只重排、只写 analysis.json，返回它的内容；供下载的文件删掉，下载时再补（ensure_export）。"""
    d = _job_dir(job_id)
    with _arrange_lock:
        meta = _meta(d)
        if req.title:
            meta["title"] = req.title
        meta["options"] = _options_json(req)
        # Older readers unpack options directly into the original dataclass.
        meta["string_overrides"] = meta["options"].pop("string_overrides")
        try:
            result = arrange(_raw(d), d, _options(meta), exports=False)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        _save_meta(d, meta)
    return JSONResponse(result)


SOURCE = "source"  # 原曲：上传的那个文件，文件名各不相同，下载和播放都用这个固定的名字
# 能取的文件：名字 → 任务目录里的路径
AUDIO_LABELS = {**STEM_LABELS, "whistle": "口哨", "bells": "铃音", "ensemble": "弦乐与其他"}
FILES = {
    "source.wav": "stems/source.wav",
    **{f"{s}.wav": f"stems/{s}.wav" for s in (*AUDIO_LABELS, ACCOMPANIMENT)},
    **{n: n for n in EXPORTS},
}


@app.get("/api/jobs/{job_id}/files")
def job_files(job_id: str) -> dict:
    """这个任务有哪些文件，name 都能交给 job_file() 取。前端的混音器和下载菜单照这个列，不自己写死。

    audio：能播放的音频，原曲加实际有的分轨（旧任务的分轨少）；downloads：下载菜单，导出文件、伴奏、各分轨。
    """
    d = _job_dir(job_id)
    downloads = [{"name": n, "label": e.label} for n, e in EXPORTS.items()] if (d / "raw.json").exists() else []
    source = _audio_dir(d)
    if source is None:
        return {"audio": [], "downloads": downloads, "audio_job": None}
    stems = [s for s in AUDIO_LABELS if (source / FILES[f"{s}.wav"]).is_file()]
    if (source / FILES[f"{ACCOMPANIMENT}.wav"]).exists():
        downloads.append({"name": f"{ACCOMPANIMENT}.wav", "label": "伴奏（去人声）"})
    downloads += [{"name": f"{s}.wav", "label": f"{AUDIO_LABELS[s]}分轨"} for s in stems]
    # mix：混音器、分轨预设默认打开的轨（加起来是原曲；主唱 / 和声和 vocals 叠在一起会重复）
    playback = "source.wav" if (source / FILES["source.wav"]).is_file() else SOURCE
    audio = [{"id": SOURCE, "label": "原曲", "name": playback, "mix": False}]
    audio += [{"id": s, "label": AUDIO_LABELS[s], "name": f"{s}.wav", "mix": s in MIX_STEMS} for s in stems]
    return {"audio": audio, "downloads": downloads, "audio_job": source.name}


@app.get("/api/jobs/{job_id}/files/{name}")
def job_file(job_id: str, name: str) -> FileResponse:
    d = _job_dir(job_id)
    meta = _meta(d)
    if name == SOURCE or name.endswith(".wav"):
        source = _audio_dir(d)
        if source is None:
            raise HTTPException(404, "尚未关联原曲")
        d = source
        if name == SOURCE:
            return FileResponse(d / _meta(d)["filename"])
    if name not in FILES:
        raise HTTPException(404)
    if name in EXPORTS and (d / "raw.json").exists():
        with _arrange_lock:
            ensure_export(lambda: _raw(d), d, name, _options(meta))
    path = d / FILES[name]
    if not path.exists():
        raise HTTPException(404, "没有这个文件")
    title = meta.get("title") or job_id
    return FileResponse(path, filename=f"{title}_{name}")


class _WebFiles(StaticFiles):
    """构建出的 assets/ 文件名带哈希，长期缓存；index.html 每次都重新验证，否则旧页面会一直引用旧的 js。"""

    def file_response(self, full_path, *args, **kwargs):
        response = super().file_response(full_path, *args, **kwargs)
        immutable = "assets" in Path(full_path).parts
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if immutable else "no-cache"
        return response


if WEB_DIST.exists():
    app.mount("/", _WebFiles(directory=WEB_DIST, html=True), name="web")


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    JOBS.mkdir(parents=True, exist_ok=True)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
