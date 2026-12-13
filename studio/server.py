"""The local service behind the window: a small HTTP + WebSocket API on 127.0.0.1 and the built interface files.

There is one process and one user. The API exists so the interface (a web page in a desktop window) and the work
(FFmpeg, models) stay apart: the page never blocks on work, and work never depends on the page being open.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__, glossary, jobs as jobs_module, llm, media, paths, settings as settings_module, store, subs
from .asr import recognizer
from .store import Project

hub = jobs_module.Hub()
manager = jobs_module.Jobs(hub)
_open: dict[str, Project] = {}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    hub.loop = asyncio.get_running_loop()
    reaper = asyncio.create_task(jobs_module.release_when_idle(manager))
    yield
    reaper.cancel()
    manager.cancel_all()
    recognizer.stop()
    llm.local_server.stop()
    for project in _open.values():
        project.close()


app = FastAPI(title="烤肉工作台", version=__version__, lifespan=lifespan)


@app.middleware("http")
async def same_origin_only(request: Request, call_next):
    """Only this program's own page may call the API (another site open in a browser must not)."""
    origin = request.headers.get("origin")
    if origin and request.url.path.startswith("/api") and urlparse(origin).netloc != request.headers.get("host"):
        return JSONResponse({"detail": "forbidden"}, status_code=403)
    response = await call_next(request)
    if request.url.path.startswith("/api"):
        response.headers["Cache-Control"] = "no-store"
    elif not request.url.path.startswith("/assets/"):
        # the page itself is always re-checked, so an updated program never runs with a stale interface;
        # the files it names carry a content hash and may be cached for good
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.exception_handler(media.MediaError)
@app.exception_handler(llm.LlmError)
async def user_error(_request: Request, exc: Exception):
    return JSONResponse({"detail": str(exc)}, status_code=422)


def project(project_id: str) -> Project:
    if project_id not in _open:
        entry = next((item for item in store.registry() if item["id"] == project_id), None)
        if entry is None:
            raise HTTPException(404, "找不到这个项目，它的文件夹可能被移动或删除了。")
        _open[project_id] = Project(entry["dir"])
    return _open[project_id]


def adopt(opened: Project) -> Project:
    _open[opened.id] = opened
    store.remember(opened)
    return opened


# --------------------------------------------------------------------------- app, settings, dialogs

@app.get("/api/app")
async def app_state():
    return {"version": __version__, "settings": settings_module.public(), "projects": store.registry(), "jobs": manager.listing(), "fonts": subs.font_families(),
            "models": jobs_module.models_state()}


@app.post("/api/models/release")
async def release_models():
    """Unload the recognition and translation models now, to give the graphics memory back."""
    if manager.active(kinds=("pipeline", "translate", "recognise", "review")):
        raise HTTPException(409, "还有识别或翻译任务在运行，先停止它们。")
    return {"models": await asyncio.to_thread(jobs_module.release_models, hub)}


@app.put("/api/settings")
async def put_settings(patch: dict):
    patch.pop("has_api_key", None)
    return settings_module.public(settings_module.update({key: value for key, value in patch.items() if key in settings_module.DEFAULTS}))


@app.post("/api/settings/key")
async def put_key(body: dict):
    try:
        settings_module.set_api_key(str(body.get("key", "")))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return settings_module.public()


@app.post("/api/settings/detect")
async def detect(body: dict):
    folder = body.get("folder")
    result = await asyncio.to_thread(settings_module.autodetect, None, [folder] if folder else None)
    return {"settings": settings_module.public(result["settings"]), "found": result["found"]}


DIALOG = r"""
import json, sys, tkinter as tk
from tkinter import filedialog
spec = json.loads(sys.argv[1])
root = tk.Tk(); root.withdraw(); root.attributes("-topmost", True); root.update()
kind, options = spec["kind"], {"title": spec.get("title") or "", "parent": root}
if spec.get("initial"):
    options["initialdir"] = spec["initial"]
if kind == "folder":
    result = filedialog.askdirectory(**options)
else:
    options["filetypes"] = [tuple(item) for item in spec.get("types") or []] + [("全部文件", "*.*")]
    result = list(filedialog.askopenfilenames(**options)) if spec.get("multiple") else filedialog.askopenfilename(**options)
sys.stdout.reconfigure(encoding="utf-8"); print(json.dumps(result or ""))
"""
DIALOG_TYPES = {
    "video": [("视频和音频", "*.mp4 *.mkv *.mov *.webm *.avi *.flv *.ts *.m4v *.wmv *.mp3 *.m4a *.wav *.flac *.aac *.ogg")],
    "subtitle": [("字幕", "*.srt *.ass *.ssa *.vtt")], "glossary": [("词典", "*.json *.txt")], "program": [("程序", "*.exe")], "model": [("模型", "*.gguf")],
}


@app.post("/api/dialog")
async def dialog(body: dict):
    """A native "open" dialog. The page cannot learn a file's real location by itself, the local service can."""
    spec = {"kind": "folder" if body.get("kind") == "folder" else "file", "title": body.get("title"), "types": DIALOG_TYPES.get(body.get("kind"), []),
            "multiple": bool(body.get("multiple")), "initial": body.get("initial")}
    python = sys.executable.replace("pythonw.exe", "python.exe")
    done = await asyncio.to_thread(subprocess.run, [python, "-X", "utf8", "-c", DIALOG, json.dumps(spec, ensure_ascii=False)], capture_output=True, text=True,
                                   encoding="utf-8", creationflags=media.HIDDEN)
    try:
        return {"path": json.loads(done.stdout.strip().splitlines()[-1])}
    except (ValueError, IndexError):
        return {"path": ""}


@app.post("/api/reveal")
async def reveal(body: dict):
    """Show a file or folder of a project in Explorer."""
    target = Path(str(body.get("path", "")))
    roots = [Path(entry["dir"]) for entry in store.registry()]
    if not target.exists() or not (any(root in target.parents or root == target for root in roots) or body.get("exported")):
        raise HTTPException(404, "这个位置不存在。")
    if sys.platform == "win32":
        subprocess.Popen(["explorer", "/select," + str(target)] if target.is_file() else ["explorer", str(target)])
    return {"ok": True}


@app.get("/api/fonts/file")
async def font_file(family: str, bold: int = 0, index: int = 0):
    files = subs.font_files(family, bold=bool(bold))
    if index >= len(files):
        raise HTTPException(404)
    return FileResponse(files[index], media_type="font/ttf", headers={"Cache-Control": "max-age=86400"})


@app.get("/api/fonts/list")
async def font_list(family: str, bold: int = 0):
    return {"count": len(subs.font_files(family, bold=bool(bold)))}


# --------------------------------------------------------------------------- events

@app.websocket("/ws")
async def events(socket: WebSocket):
    origin = socket.headers.get("origin")
    if origin and urlparse(origin).netloc != socket.headers.get("host"):
        await socket.close()
        return
    await socket.accept()
    hub.clients.add(socket)
    try:
        await socket.send_json({"type": "hello", "jobs": manager.listing()})
        while True:
            await socket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        hub.clients.discard(socket)


@app.post("/api/jobs/{job_id}/cancel")
async def cancel_job(job_id: str):
    return {"ok": manager.cancel(job_id)}


from . import api_project  # noqa: E402 - routes that need the objects defined above

app.include_router(api_project.router)

if paths.STATIC_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(paths.STATIC_DIR), html=True), name="web")
else:
    @app.get("/")
    async def no_interface():
        return Response("界面文件还没有生成：在 web 目录运行 npm run build。", media_type="text/plain; charset=utf-8")
