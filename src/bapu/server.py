"""本地 Web 服务：上传音频 → 后台扒谱 → 前端查看、试听、修正、下载。"""

import hashlib
import json
import shutil
import threading
import traceback
from dataclasses import asdict
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .separate import MIX_STEMS, STEM_LABELS, STEMS
from .pipeline import (ACCOMPANIMENT, EXPORTS, MELODY, PARTS, Options, PartSpec, arrange, ensure_export, load_or_transcribe,
                       load_raw, raw_parts, read_edits, set_edit)

ROOT = Path(__file__).resolve().parents[2]
JOBS = ROOT / "out" / "jobs"
WEB_DIST = ROOT / "web" / "dist"

app = FastAPI(title="bapu")
_lock = threading.Lock()  # GPU 一次只跑一个任务
_arrange_lock = threading.Lock()  # 编排和补导出文件一次只做一件，文件才和选项对得上
_status: dict[str, dict] = {}


def _job_dir(job_id: str) -> Path:
    d = JOBS / job_id
    if not d.is_dir() or not job_id.isalnum():
        raise HTTPException(404, "任务不存在")
    return d


def _meta(d: Path) -> dict:
    p = d / "meta.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def _save_meta(d: Path, meta: dict) -> None:
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


def _options(meta: dict) -> Options:
    return Options(**meta.get("options", {}), title=meta.get("title", ""))


def _options_json(o: Options) -> dict:
    """存进 meta.json、给前端的编排选项：全部字段带默认值，标题另存"""
    return {k: v for k, v in asdict(o).items() if k != "title"}


def _raw(d: Path) -> dict:
    """模型结果，手改过的声部已经换进去"""
    if not (d / "raw.json").exists():
        raise HTTPException(404, "还没分析完")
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
        progress("编排导出", 0.97)
        with _arrange_lock:
            arrange(raw, d, _options(_meta(d)))
        _status[job_id] = {"state": "done", "stage": "完成", "progress": 1}
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        _status[job_id] = {"state": "error", "stage": str(e), "progress": 0}


@app.post("/api/jobs")
async def create_job(file: UploadFile) -> dict:
    data = await file.read()
    job_id = hashlib.sha1(data).hexdigest()[:12]
    d = JOBS / job_id
    name = Path(file.filename or "audio").name
    if not (d / "analysis.json").exists():
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_bytes(data)
        _save_meta(d, {"filename": name, "title": Path(name).stem, "options": {}})
        threading.Thread(target=_run, args=(job_id,), daemon=True).start()
    return {"id": job_id}


@app.get("/api/jobs")
def list_jobs() -> list[dict]:
    out = []
    if JOBS.exists():
        for d in sorted(JOBS.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            m = _meta(d)
            if m:
                out.append({"id": d.name, "title": m.get("title"), **_state(d.name)})
    return out


def _state(job_id: str) -> dict:
    if job_id in _status:
        return _status[job_id]
    if (JOBS / job_id / "analysis.json").exists():
        return {"state": "done", "stage": "完成", "progress": 1}
    return {"state": "error", "stage": "任务中断，请重新上传", "progress": 0}


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str) -> dict:
    m = _meta(_job_dir(job_id))
    return {"id": job_id, "title": m.get("title"), "options": _options_json(_options(m)), **_state(job_id)}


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
    return FileResponse(p, media_type="application/json")


@app.get("/api/jobs/{job_id}/parts")
def job_parts(job_id: str) -> JSONResponse:
    """各声部的名字和原始转写（raw.json 里的音符，手改过的用改后的），按 PARTS 的顺序。哪一版见 analysis 的 notes_version。"""
    d = _job_dir(job_id)
    notes = raw_parts(_raw(d), _options(_meta(d)))
    edited = read_edits(d)
    return JSONResponse([_part_json(p, notes[p.id], p.id in edited) for p in PARTS if p.id in notes])


def _part_json(p: PartSpec, notes: list[dict], edited: bool) -> dict:
    return {"id": p.id, "label": p.label, "melody": p is MELODY, "edited": edited, "notes": notes}


class NoteIn(BaseModel):
    onset: float = Field(ge=0)
    offset: float
    pitch: int = Field(ge=0, le=127)
    velocity: int = Field(80, ge=1, le=127)


def _set_edit(job_id: str, part: str, notes: list[dict] | None) -> JSONResponse:
    """改一个声部的音符（None 为恢复模型结果）再重新编排；返回新的 analysis 和这个声部现在的样子。"""
    d = _job_dir(job_id)
    _raw(d)  # 没分析完时 404
    with _arrange_lock:
        opts = _options(_meta(d))
        try:
            raw = set_edit(d, part, notes, opts)
        except KeyError:
            raise HTTPException(404, "没有这个声部") from None
        result = arrange(raw, d, opts, exports=False)
        edited = part in read_edits(d)
    spec = next(p for p in PARTS if p.id == part)
    return JSONResponse({"analysis": result, "part": _part_json(spec, raw_parts(raw, opts)[part], edited)})


@app.put("/api/jobs/{job_id}/parts/{part}")
def edit_part(job_id: str, part: str, notes: list[NoteIn]) -> JSONResponse:
    """用手改后的全部音符代替这个声部的转写结果"""
    return _set_edit(job_id, part, [n.model_dump() for n in notes])


@app.delete("/api/jobs/{job_id}/parts/{part}")
def reset_part(job_id: str, part: str) -> JSONResponse:
    """丢掉这个声部的手改，回到模型结果"""
    return _set_edit(job_id, part, None)


@app.post("/api/jobs/{job_id}/arrange")
def rearrange(job_id: str, req: Options) -> JSONResponse:
    """只重排、只写 analysis.json，返回它的内容；供下载的文件删掉，下载时再补（ensure_export）。"""
    d = _job_dir(job_id)
    with _arrange_lock:
        meta = _meta(d)
        if req.title:
            meta["title"] = req.title
        meta["options"] = _options_json(req)
        _save_meta(d, meta)
        result = arrange(_raw(d), d, _options(meta), exports=False)
    return JSONResponse(result)


SOURCE = "source"  # 原曲：上传的那个文件，文件名各不相同，下载和播放都用这个固定的名字
# 能取的文件：名字 → 任务目录里的路径
FILES = {
    **{f"{s}.wav": f"stems/{s}.wav" for s in (*STEMS, ACCOMPANIMENT)},
    **{n: n for n in EXPORTS},
}


@app.get("/api/jobs/{job_id}/files")
def job_files(job_id: str) -> dict:
    """这个任务有哪些文件，name 都能交给 job_file() 取。前端的混音器和下载菜单照这个列，不自己写死。

    audio：能播放的音频，原曲加实际有的分轨（旧任务的分轨少）；downloads：下载菜单，导出文件、伴奏、各分轨。
    """
    d = _job_dir(job_id)
    stems = [s for s in STEMS if (d / FILES[f"{s}.wav"]).exists()]
    downloads = [{"name": n, "label": e.label} for n, e in EXPORTS.items()] if (d / "raw.json").exists() else []
    if (d / FILES[f"{ACCOMPANIMENT}.wav"]).exists():
        downloads.append({"name": f"{ACCOMPANIMENT}.wav", "label": "伴奏（去人声）"})
    downloads += [{"name": f"{s}.wav", "label": f"{STEM_LABELS[s]}分轨"} for s in stems]
    # mix：混音器、分轨预设默认打开的轨（加起来是原曲；主唱 / 和声和 vocals 叠在一起会重复）
    audio = [{"id": SOURCE, "label": "原曲", "name": SOURCE, "mix": False}]
    audio += [{"id": s, "label": STEM_LABELS[s], "name": f"{s}.wav", "mix": s in MIX_STEMS} for s in stems]
    return {"audio": audio, "downloads": downloads}


@app.get("/api/jobs/{job_id}/files/{name}")
def job_file(job_id: str, name: str) -> FileResponse:
    d = _job_dir(job_id)
    meta = _meta(d)
    if name == SOURCE:
        return FileResponse(d / meta["filename"])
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

    def file_response(self, full_path, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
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
