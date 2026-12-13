"""Project routes: create/open, edit cues, glossary, media for the player, and starting work."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response

from . import export, glossary, jobs as jobs_module, media, paths, qc, settings as settings_module, store, subs
from .store import Project, text_hash

router = APIRouter(prefix="/api")


def _server():
    from . import server
    return server


def _project(project_id: str) -> Project:
    return _server().project(project_id)


def _full(project: Project) -> dict:
    cues = project.cues()
    issues = jobs_module.findings(project, cues)
    return {"project": project.summary(), "cues": cues, "issues": issues, "issue_summary": qc.summary(issues), "terms": glossary.effective(project),
            "jobs": [job.public() for job in _server().manager.active(project.id)]}


def _publish(project: Project, change: dict) -> dict:
    event = jobs_module.change_event(project, change)
    _server().hub.publish(event)
    return event


# --------------------------------------------------------------------------- create / open

def _start_pipeline(project: Project, steps: list[str]):
    manager = _server().manager
    if manager.active(project.id, ("pipeline",)):
        raise HTTPException(409, "这个项目的自动流程已经在运行。")
    chosen = settings_module.load()["translate"]
    if not (chosen["engine"] == "api" and chosen.get("ai_review", True)):
        steps = [step for step in steps if step != "review"]      # AI review needs an online model: do not show a step that will not run
    return manager.start("pipeline", "自动处理", project, lambda job: jobs_module.pipeline(project, job, steps), heavy=True, steps=steps)


def _adopt_media(project: Project, path: Path, settings: dict) -> None:
    info = media.probe(settings_module.tool(settings, "ffprobe"), path)
    project.set_meta("media", info)
    project.set_meta("audio_index", media.default_audio(info))
    source = project.meta("source") or {}
    project.set_meta("source", {**source, "path": str(path)})


@router.post("/projects")
async def create_project(body: dict):
    """A new project from a local file or a video address; by default the whole automatic flow starts at once."""
    server, settings = _server(), settings_module.load()
    path, url = str(body.get("path") or "").strip().strip('"'), str(body.get("url") or "").strip()
    root = Path(settings["projects_root"])
    root.mkdir(parents=True, exist_ok=True)
    steps = body.get("steps") or ["prepare", "asr", "translate", "review"]
    if path:
        source = Path(path)
        if not source.is_file():
            raise HTTPException(422, "找不到这个文件。")
        info = await asyncio.to_thread(media.probe, settings_module.tool(settings, "ffprobe"), source)
        project = Project.create(root, body.get("name") or source.stem, source={"kind": "file", "path": str(source)}, languages=body.get("languages"))
        project.set_meta("media", info)
        project.set_meta("audio_index", media.default_audio(info))
        server.adopt(project)
        server.manager.start("preview", "准备预览", project, lambda job: jobs_module.make_preview(project, job))
        if body.get("start", True) and info["audio"]:
            _start_pipeline(project, steps)
    elif re.match(r"https?://", url):
        project = Project.create(root, body.get("name") or "网络视频", source={"kind": "url", "url": url, "path": ""}, languages=body.get("languages"))
        server.adopt(project)

        async def fetch(job):
            from . import download
            result = await asyncio.to_thread(download.fetch, url, project.dir / "media", settings, lambda value, text: job.update(progress=value, message=text), job.cancel)
            _adopt_media(project, Path(result["path"]), settings)
            if result.get("title") and not body.get("name"):
                project.set_meta("name", paths.safe_name(result["title"]))
            store.remember(project)
            server.hub.publish({"type": "project", "project": project.summary()})
            server.manager.start("preview", "准备预览", project, lambda inner: jobs_module.make_preview(project, inner))
            if body.get("start", True):
                _start_pipeline(project, steps)
            return {"title": result.get("title")}
        server.manager.start("download", "下载视频", project, fetch)
    else:
        raise HTTPException(422, "请选择一个视频文件，或粘贴以 http 开头的视频地址。")
    return _full(project)


@router.post("/projects/open")
async def open_project(body: dict):
    directory = Path(str(body.get("dir") or ""))
    if not (directory / "project.db").is_file():
        raise HTTPException(422, "这个文件夹不是烤肉工作台的项目。")
    return _full(_server().adopt(Project(directory)))


@router.get("/projects/{project_id}")
async def get_project(project_id: str):
    project = _project(project_id)
    store.remember(project)
    return _full(project)


@router.delete("/projects/{project_id}")
async def forget_project(project_id: str):
    """Takes the project off the list. Its folder and files are left exactly where they are."""
    server = _server()
    if server.manager.active(project_id):
        raise HTTPException(409, "这个项目还有任务在运行，先停止它们。")
    opened = server._open.pop(project_id, None)
    if opened is not None:
        opened.close()
    store.forget(project_id)
    return {"ok": True}


@router.patch("/projects/{project_id}")
async def patch_project(project_id: str, body: dict):
    project = _project(project_id)
    if "name" in body and str(body["name"]).strip():
        project.set_meta("name", str(body["name"]).strip()[:80])
    if "notes" in body:
        project.set_meta("notes", str(body["notes"]))
    if "style" in body:
        project.set_meta("style", {**project.style(), **{key: value for key, value in body["style"].items() if key in store.DEFAULT_STYLE}})
    if "languages" in body:
        project.set_meta("languages", {**(project.meta("languages") or {}), **body["languages"]})
    if "audio_index" in body and body["audio_index"] != project.meta("audio_index"):
        info = project.meta("media")
        if not any(track["index"] == body["audio_index"] for track in info["audio"]):
            raise HTTPException(422, "没有这条音轨。")
        project.set_meta("audio_index", body["audio_index"])        # another track: the recognition audio and preview are rebuilt on demand
        for name in ("audio.wav", "peaks.u8", "preview.mp4"):
            project.media_path(name).unlink(missing_ok=True)
        project.set_meta("speech", [])
        project.set_asr_blocks([])
        _server().manager.start("preview", "准备预览", project, lambda job: jobs_module.make_preview(project, job))
    if "source_path" in body:
        _adopt_media(project, Path(str(body["source_path"])), settings_module.load())
    store.remember(project)
    project.set_meta("rev", int(project.meta("rev", 0)) + 1)
    event = jobs_module.change_event(project, {"rev": project.meta("rev"), "upsert": [], "remove": []})
    _server().hub.publish({"type": "project", "project": project.summary()})
    return {"project": project.summary(), "issues": event["issues"], "issue_summary": event["issue_summary"]}


# --------------------------------------------------------------------------- cues

@router.post("/projects/{project_id}/ops")
async def cue_ops(project_id: str, body: dict):
    project = _project(project_id)
    ops = body.get("ops") or []
    for op in ops:                                   # a hand-edited translation counts as checked against the current original
        if op.get("op") == "set" and "target" in op.get("fields", {}) and "target_by" not in op["fields"]:
            current = project.get([op["id"]]).get(op["id"])
            if current is not None:
                source = op["fields"].get("source", current["source"])
                op["fields"].update({"target_by": "manual" if op["fields"]["target"].strip() else "", "target_of": text_hash(source)})
        if op.get("op") == "set" and "source" in op.get("fields", {}) and "source_by" not in op["fields"]:
            op["fields"]["source_by"] = "manual"
    return _publish(project, project.apply(str(body.get("label") or "编辑"), ops))


@router.post("/projects/{project_id}/undo")
async def undo(project_id: str):
    project = _project(project_id)
    change = project.undo()
    return _publish(project, change) if change else {"nothing": True}


@router.post("/projects/{project_id}/redo")
async def redo(project_id: str):
    project = _project(project_id)
    change = project.redo()
    return _publish(project, change) if change else {"nothing": True}


@router.post("/projects/{project_id}/fix")
async def quick_fix(project_id: str, body: dict):
    """The one-click fix of a finding: timing fixes are edits, text fixes start a small job."""
    project = _project(project_id)
    cues = project.cues()
    index = next((i for i, cue in enumerate(cues) if cue["id"] == body.get("cue_id")), None)
    if index is None:
        raise HTTPException(404, "这条字幕已经不在了。")
    cue, fix = cues[index], body.get("fix")
    if fix in ("trim", "extend"):
        ops = qc.fix_ops(cue, cues[index + 1] if index + 1 < len(cues) else None, fix)
        return _publish(project, project.apply("调整时间", ops))
    if fix == "apply":
        suggestion = next((item["suggestion"] for item in project.ai_issues().get(cue["id"], []) if item.get("suggestion")), "")
        if not suggestion:
            raise HTTPException(404, "这条建议已经失效。")
        return _publish(project, project.apply("采纳 AI 建议", [{"op": "set", "id": cue["id"], "fields": {"target": suggestion, "target_by": "ai", "target_of": text_hash(cue["source"])}}]))
    raise HTTPException(422, "这个修复需要通过“重新翻译”或“重新识别”来完成。")


@router.post("/projects/{project_id}/dismiss")
async def dismiss(project_id: str, body: dict):
    project = _project(project_id)
    project.dismiss(str(body["cue_id"]), str(body["rule"]), restore=bool(body.get("restore")))
    return _publish(project, {"rev": project.meta("rev", 0), "upsert": [], "remove": []})


@router.post("/projects/{project_id}/import-subtitles")
async def import_subtitles(project_id: str, body: dict):
    """Bring in an existing subtitle file as the original text, or as the translation of the cues already there."""
    project, path, role = _project(project_id), Path(str(body.get("path") or "")), body.get("role", "source")
    if not path.is_file():
        raise HTTPException(422, "找不到这个字幕文件。")
    incoming, existing, ops = subs.parse_file(path), project.cues(), []
    if not incoming:
        raise HTTPException(422, "这个文件里没有读到字幕。")
    if role == "source" or not existing:
        field, by = ("source", "source_by") if role == "source" else ("target", "target_by")
        ops = [{"op": "add", "cue": {"start": item["start"], "end": item["end"], field: item["text"], by: "import"}} for item in incoming]
    else:                                             # translations go onto the cue they overlap most; the rest become new cues
        merged: dict[str, list[str]] = {}
        for item in incoming:
            best = max(existing, key=lambda cue: min(cue["end"], item["end"]) - max(cue["start"], item["start"]))
            overlap = min(best["end"], item["end"]) - max(best["start"], item["start"])
            if overlap >= 0.4 * (item["end"] - item["start"]):
                merged.setdefault(best["id"], []).append(item["text"])
            else:
                ops.append({"op": "add", "cue": {"start": item["start"], "end": item["end"], "target": item["text"], "target_by": "import"}})
        by_id = {cue["id"]: cue for cue in existing}
        ops += [{"op": "set", "id": cue_id, "fields": {"target": "\n".join(texts), "target_by": "import", "target_of": text_hash(by_id[cue_id]["source"])}}
                for cue_id, texts in merged.items()]
    return _publish(project, project.apply(f"导入字幕 {path.name}", ops))


# --------------------------------------------------------------------------- media for the player

@router.get("/projects/{project_id}/video")
async def video(project_id: str, request: Request):
    project = _project(project_id)
    preview = project.meta("preview") or {}
    if preview.get("state") != "ready":
        raise HTTPException(404, "预览还没有准备好。")
    path = Path(project.meta("media")["path"]) if preview.get("mode") == "direct" else project.media_path("preview.mp4")
    if not path.is_file():
        raise HTTPException(404, "找不到视频文件。")
    kind = "video/webm" if path.suffix.lower() == ".webm" else "video/mp4"
    return FileResponse(path, media_type=kind)


@router.get("/projects/{project_id}/peaks")
async def peaks(project_id: str):
    path = _project(project_id).media_path("peaks.u8")
    if not path.is_file():
        raise HTTPException(404)
    return Response(path.read_bytes(), media_type="application/octet-stream")


@router.get("/projects/{project_id}/subtitles.ass")
async def subtitles_ass(project_id: str):
    project = _project(project_id)
    return Response(subs.to_ass(project.cues(), project.style(), project.meta("media")), media_type="text/plain; charset=utf-8")


# --------------------------------------------------------------------------- glossary

@router.post("/projects/{project_id}/terms")
async def put_term(project_id: str, body: dict):
    project = _project(project_id)
    if not str(body.get("source") or "").strip() or not str(body.get("target") or "").strip():
        raise HTTPException(422, "原文和译文都要填写。")
    if body.get("scope") == "project":
        if body.get("id"):
            glossary.delete_shared(body["id"])
        project.put_term(body)
    else:
        if body.get("id"):
            project.delete_term(body["id"])
        glossary.put_shared(body)
    wrong, right = str(body["source"]).strip(), str(body["target"]).strip()
    affected = [cue for cue in project.cues() if wrong in cue["source"]]
    change = {"rev": project.meta("rev", 0), "upsert": [], "remove": []}
    if body.get("kind") == "asr_fix" and affected:      # a recognition fix corrects what is already recognised, as one undo step
        change = project.apply(f"识别纠错：{wrong} → {right}", [{"op": "set", "id": cue["id"], "fields": {"source": cue["source"].replace(wrong, right)}} for cue in affected])
    event = _publish(project, change)
    return {"terms": glossary.effective(project), "affected": [cue["id"] for cue in affected if cue["target"].strip()], "issues": event["issues"],
            "issue_summary": event["issue_summary"]}


@router.get("/projects/{project_id}/terms/candidates")
async def term_candidates(project_id: str):
    """Words that look like names and have no fixed translation yet."""
    project = _project(project_id)
    return {"candidates": await asyncio.to_thread(glossary.candidates, project.cues(), glossary.effective(project))}


@router.delete("/projects/{project_id}/terms/{term_id}")
async def delete_term(project_id: str, term_id: str):
    project = _project(project_id)
    project.delete_term(term_id)
    glossary.delete_shared(term_id)
    event = _publish(project, {"rev": project.meta("rev", 0), "upsert": [], "remove": []})
    return {"terms": glossary.effective(project), "issues": event["issues"], "issue_summary": event["issue_summary"]}


@router.post("/projects/{project_id}/terms/import")
async def import_terms(project_id: str, body: dict):
    project, path = _project(project_id), Path(str(body.get("path") or ""))
    if not path.is_file():
        raise HTTPException(422, "找不到这个词典文件。")
    try:
        terms = glossary.parse_file(path)
    except ValueError as exc:
        raise HTTPException(422, "这个文件的格式读不懂。") from exc
    for term in terms:
        glossary.put_shared(term)
    _publish(project, {"rev": project.meta("rev", 0), "upsert": [], "remove": []})
    return {"terms": glossary.effective(project), "imported": len(terms)}


# --------------------------------------------------------------------------- starting work

@router.post("/projects/{project_id}/run")
async def run(project_id: str, body: dict):
    """Start a piece of work. kind: pipeline | translate | recognise | review | export | subtitles."""
    project, manager, kind = _project(project_id), _server().manager, body.get("kind")
    settings = settings_module.load()
    ids = [str(item) for item in body.get("cue_ids") or []]
    if kind == "pipeline":
        job = _start_pipeline(project, body.get("steps") or ["prepare", "asr", "translate", "review"])
    elif kind == "translate":
        title = f"重新翻译 {len(ids)} 句" if ids else "翻译"

        async def work(job):
            result = await jobs_module.translate_some(project, job, settings, ids or None, label=title)
            if not ids:
                jobs_module.set_stage(project, job.hub, "translate", "done")
            return result
        job = manager.start("translate", title, project, work, heavy=True)
    elif kind == "recognise":
        job = manager.start("recognise", f"重新识别 {len(ids)} 句" if ids else "重新识别这一段", project,
                            lambda job: jobs_module.recognise_range(project, job, settings, ids, body.get("start"), body.get("end"), then_translate=bool(body.get("translate", True))),
                            heavy=True)
    elif kind == "review":
        job = manager.start("review", "AI 复查", project, lambda job: jobs_module.review_some(project, job, settings, ids or None), heavy=True)
    elif kind == "subtitles":
        files = export.write_subtitles(project, [item for item in body.get("formats") or ["zh.srt"] if item in export.SUBTITLE_KINDS], export.output_dir(project, body.get("folder")))
        return {"files": files, "folder": str(Path(files[0]).parent) if files else ""}
    elif kind == "export":
        mode = "soft" if body.get("mode") == "soft" else "burn"
        job = manager.start("export", "导出硬字幕视频" if mode == "burn" else "导出软字幕视频", project,
                            lambda job: export.export_video(project, job, kind=mode, height=body.get("height"), directory=export.output_dir(project, body.get("folder")),
                                                            encoder=settings["export"].get("encoder", "auto")))
    else:
        raise HTTPException(422, "不认识的操作。")
    return {"job": job.public()}
