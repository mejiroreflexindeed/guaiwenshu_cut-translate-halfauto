"""Background work: what runs, what it reports, how it is cancelled, and the one-click pipeline.

Jobs run beside the interface (asyncio tasks, heavy parts in threads or child processes) and report through the
hub, so the window stays responsive during hour-long work. Every job leaves the project in a consistent state:
finished blocks and translated sentences are already saved, and running it again continues from there.
"""

from __future__ import annotations

import asyncio
import threading
import time
import traceback
import uuid
from typing import Awaitable, Callable

import numpy as np

from . import glossary, llm, media, paths, qc, segment, settings as settings_module, translate
from .asr import recognizer
from .store import Project

BLOCK_MS = 120_000                 # recognition is checkpointed about every two minutes of audio
STEP_LABELS = {"prepare": "准备音频", "asr": "识别语音", "translate": "翻译", "review": "AI 复查"}


class Hub:
    """Sends events to every open window. Safe to call from any thread."""

    def __init__(self) -> None:
        self.clients: set = set()
        self.loop: asyncio.AbstractEventLoop | None = None

    def publish(self, message: dict) -> None:
        if self.loop is None:
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop:
            self.loop.create_task(self._send(message))
        else:
            asyncio.run_coroutine_threadsafe(self._send(message), self.loop)

    async def _send(self, message: dict) -> None:
        for client in list(self.clients):
            try:
                await client.send_json(message)
            except Exception:  # noqa: BLE001 - a closed window is simply dropped
                self.clients.discard(client)


class Job:
    def __init__(self, hub: Hub, kind: str, title: str, project_id: str | None) -> None:
        self.hub, self.id, self.kind, self.title, self.project_id = hub, uuid.uuid4().hex[:10], kind, title, project_id
        self.status, self.progress, self.message, self.error, self.result = "queued", None, "排队中…", "", None
        self.created, self.ended = time.time(), None
        self.steps: list[dict] = []
        self.cancel = threading.Event()
        self.on_cancel: list[Callable[[], None]] = []
        self._last_sent = 0.0

    def public(self) -> dict:
        return {"id": self.id, "kind": self.kind, "title": self.title, "project": self.project_id, "status": self.status, "progress": self.progress,
                "message": self.message, "error": self.error, "steps": self.steps, "created": self.created, "ended": self.ended, "result": self.result}

    def update(self, *, progress: float | None = None, message: str | None = None, force: bool = False) -> None:
        if progress is not None:
            self.progress = max(0.0, min(1.0, float(progress)))
            active = next((step for step in self.steps if step["status"] == "running"), None)
            if active is not None:
                active["progress"] = self.progress
        if message is not None:
            self.message = message
        now = time.monotonic()
        if force or now - self._last_sent > 0.2:
            self._last_sent = now
            self.hub.publish({"type": "job", "job": self.public()})

    def step(self, key: str) -> None:
        """Mark the previous pipeline step done and this one running."""
        for item in self.steps:
            if item["status"] == "running":
                item["status"], item["progress"] = "done", 1.0
            if item["key"] == key:
                item["status"], item["progress"] = "running", 0.0
        self.progress = 0.0
        self.update(message=STEP_LABELS.get(key, key) + "…", force=True)


class Jobs:
    def __init__(self, hub: Hub) -> None:
        self.hub = hub
        self.jobs: dict[str, Job] = {}
        self.heavy = asyncio.Lock()            # recognition and local translation share one graphics card: one at a time
        self.tasks: set[asyncio.Task] = set()

    def active(self, project_id: str | None = None, kinds: tuple[str, ...] | None = None) -> list[Job]:
        return [job for job in self.jobs.values() if job.status in ("queued", "running") and (project_id is None or job.project_id == project_id)
                and (kinds is None or job.kind in kinds)]

    def listing(self) -> list[dict]:
        recent = sorted(self.jobs.values(), key=lambda job: job.created)[-40:]
        return [job.public() for job in recent]

    def start(self, kind: str, title: str, project: Project | None, runner: Callable[[Job], Awaitable[dict | None]], *, heavy: bool = False,
              steps: list[str] | None = None) -> Job:
        job = Job(self.hub, kind, title, project.id if project else None)
        job.steps = [{"key": key, "label": STEP_LABELS.get(key, key), "status": "waiting", "progress": 0.0} for key in steps or []]
        self.jobs[job.id] = job

        async def run() -> None:
            try:
                if heavy:
                    async with self.heavy:
                        if job.cancel.is_set():
                            raise media.Cancelled()
                        job.status = "running"
                        job.update(message="开始…", force=True)
                        job.result = await runner(job)
                else:
                    job.status = "running"
                    job.update(message="开始…", force=True)
                    job.result = await runner(job)
                if job.cancel.is_set():
                    raise media.Cancelled()
                job.status, job.progress = "done", 1.0
                for item in job.steps:
                    if item["status"] in ("running", "waiting"):
                        item["status"] = "done" if item["status"] == "running" else "skipped"
            except (media.Cancelled, asyncio.CancelledError):
                job.status, job.message = "cancelled", "已停止，已完成的部分都保留着"
            except (media.MediaError, llm.LlmError) as exc:
                job.status, job.error, job.message = "error", str(exc), str(exc)
            except Exception as exc:  # noqa: BLE001 - shown to the user as a failed job, details go to the log
                log = paths.app_data() / "logs" / "errors.log"
                log.parent.mkdir(parents=True, exist_ok=True)
                with open(log, "a", encoding="utf-8") as handle:
                    handle.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] {kind} {title}\n{traceback.format_exc()}")
                job.status, job.error = "error", f"出了意料之外的问题（{type(exc).__name__}: {exc}）。详细记录在 {log}"
                job.message = job.error
            finally:
                for item in job.steps:
                    if item["status"] == "running":
                        item["status"] = "stopped"
                job.ended = time.time()
                job.update(force=True)
                if heavy:
                    models_changed(self.hub)          # stopping a job may have ended a model's process
                if project is not None:
                    self.hub.publish({"type": "project", "project": project.summary()})
        task = asyncio.get_running_loop().create_task(run())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        job.update(force=True)
        return job

    def cancel(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if job is None or job.status not in ("queued", "running"):
            return False
        job.cancel.set()
        job.update(message="正在停止…", force=True)
        for hook in job.on_cancel:
            try:
                hook()
            except Exception:  # noqa: BLE001
                pass
        return True

    def cancel_all(self) -> None:
        for job in self.active():
            self.cancel(job.id)


# --------------------------------------------------------------------------- models held in graphics memory

IDLE_RELEASE_SECONDS = 180


def models_state() -> dict:
    """Which models are loaded right now (they hold graphics memory while they are)."""
    return {"asr": recognizer.running(), "llm": llm.local_server.running()}


def models_changed(hub: Hub) -> None:
    hub.publish({"type": "models", "models": models_state()})


def release_models(hub: Hub) -> dict:
    recognizer.stop()
    llm.local_server.stop()
    models_changed(hub)
    return models_state()


async def release_when_idle(manager: "Jobs") -> None:
    """Give the graphics memory back once nothing has used a model for a few minutes. They load again on demand."""
    while True:
        await asyncio.sleep(20)
        if manager.active(kinds=("pipeline", "translate", "recognise", "review")):
            continue
        now, changed = time.monotonic(), False
        if recognizer.running() and now - recognizer.last_used > IDLE_RELEASE_SECONDS:
            recognizer.stop()
            changed = True
        if llm.local_server.running() and now - llm.local_server.last_used > IDLE_RELEASE_SECONDS:
            await asyncio.to_thread(llm.local_server.stop)
            changed = True
        if changed:
            models_changed(manager.hub)


# --------------------------------------------------------------------------- what changed, as the window needs it

def findings(project: Project, cues: list[dict] | None = None) -> dict:
    cues = project.cues() if cues is None else cues
    stages = project.meta("stages") or {}
    media_info = project.meta("media") or {}
    speech = project.meta("speech")
    return qc.check(cues, terms=glossary.effective(project), speech=speech if speech else None, duration_ms=media_info.get("duration_ms", 0),
                    style=project.style(), ai=project.ai_issues(), dismissed=project.dismissed(), translating_done=stages.get("translate") == "done")


def change_event(project: Project, change: dict) -> dict:
    """A cue change plus everything derived from it that the window shows."""
    issues = findings(project)
    return {"type": "cues", "project": project.id, "rev": change["rev"], "upsert": change["upsert"], "remove": change["remove"],
            "issues": issues, "issue_summary": qc.summary(issues), "history": project.history_state()}


def set_stage(project: Project, hub: Hub, key: str, value: str) -> None:
    stages = project.meta("stages") or {}
    stages[key] = value
    project.set_meta("stages", stages)
    hub.publish({"type": "project", "project": project.summary()})


# --------------------------------------------------------------------------- steps

async def prepare(project: Project, job: Job, settings: dict) -> None:
    """The recognition audio and the waveform. Skipped when they are already there."""
    info, wav = project.meta("media"), project.media_path("audio.wav")
    audio_index = project.meta("audio_index")
    if audio_index is None:
        raise media.MediaError("这个视频没有声音，无法识别语音。可以导入已有的字幕文件。")
    if not wav.is_file():
        ffmpeg = settings_module.tool(settings, "ffmpeg")
        if not ffmpeg:
            raise media.MediaError("没有找到 FFmpeg，请在设置里指定。")
        await asyncio.to_thread(media.extract_audio, ffmpeg, info, audio_index, wav, on_progress=lambda value: job.update(progress=value, message="提取音频…"),
                                cancel=job.cancel, log_path=project.dir / "logs" / "ffmpeg.log")
    if not project.media_path("peaks.u8").is_file():
        await asyncio.to_thread(media.make_peaks, wav, project.media_path("peaks.u8"))
        job.hub.publish({"type": "project", "project": project.summary()})
    set_stage(project, job.hub, "prepare", "done")


def _blocks(speech: list[list[int]], duration_ms: int) -> list[tuple[int, int]]:
    """Group speech regions into blocks of about BLOCK_MS, cutting where people are silent."""
    blocks, start, end = [], None, 0
    for left, right in speech:
        if start is None:
            start = left
        elif right - start > BLOCK_MS and left - end >= 600 or right - start > BLOCK_MS * 2:
            blocks.append((max(0, start - 300), min(duration_ms, end + 300)))
            start = left
        end = right
    if start is not None:
        blocks.append((max(0, start - 300), min(duration_ms, end + 300)))
    return blocks


async def _load_recognizer(job: Job, settings: dict) -> dict:
    model = settings["asr"]["model"]
    if not model:
        raise media.MediaError("还没有选择语音识别模型，请在设置里选择。")
    gpu = settings_module.gpu_info()
    if llm.local_server.running() and gpu is not None and gpu["free_mb"] < 6000:
        llm.local_server.stop()                  # make room on the graphics card; it is started again when needed
    job.on_cancel.append(recognizer.stop)
    job.update(message="正在加载识别模型…", force=True)
    loaded = await asyncio.to_thread(recognizer.ensure, model, settings["asr"].get("device", "auto"), job.cancel)
    models_changed(job.hub)
    return loaded


async def recognise(project: Project, job: Job, settings: dict) -> dict:
    """Recognise every block that is not done yet. Cues appear in the project block by block."""
    wav, language = project.media_path("audio.wav"), (project.meta("languages") or {}).get("source", "ja")
    duration = media.wav_duration_ms(wav)
    loaded = await _load_recognizer(job, settings)
    if not project.asr_blocks():
        job.update(message="正在找出有人说话的地方…", force=True)
        speech = await asyncio.to_thread(recognizer.speech_map, wav, job.cancel, lambda value: job.update(progress=value * 0.05))
        project.set_meta("speech", speech)
        project.set_asr_blocks(_blocks(speech, duration))
        job.hub.publish({"type": "project", "project": project.summary()})
    blocks = project.asr_blocks()
    peaks = np.frombuffer(project.media_path("peaks.u8").read_bytes(), dtype=np.uint8)
    terms, total, added = glossary.effective(project), sum(block["end"] - block["start"] for block in blocks) or 1, 0
    finished = sum(block["end"] - block["start"] for block in blocks if block["done"])
    set_stage(project, job.hub, "asr", "partial")
    for block in blocks:
        if block["done"]:
            continue
        if job.cancel.is_set():
            raise media.Cancelled()
        # an interrupted attempt may have left cues of this block behind: remove the untouched ones before redoing it
        leftovers = [cue for cue in project.cues() if block["start"] <= cue["start"] < block["end"] and cue["source_by"] == "asr" and cue["target_by"] != "manual"]
        if leftovers:
            job.hub.publish(change_event(project, project.apply("清理未完成的识别", [{"op": "del", "id": cue["id"]} for cue in leftovers], undoable=False)))
        base = finished

        def progress(value: float, base: int = base, block: dict = block) -> None:
            job.update(progress=0.05 + 0.95 * (base + value * (block["end"] - block["start"])) / total,
                       message=f"识别语音… {media_clock(block['start'])} / {media_clock(duration)}（{loaded.get('device', '')}）")
        segments = await asyncio.to_thread(recognizer.transcribe, wav, block["start"], block["end"], language=language, prompt=settings["asr"].get("prompt", ""),
                                           cancel=job.cancel, on_progress=progress)
        recognizer.last_used = time.monotonic()
        cues = segment.settle(segment.build_cues(segments, peaks=peaks, speech=project.meta("speech") or None, terms=terms, language=language,
                                                 floor=block["start"], ceiling=block["end"]), floor=block["start"], ceiling=block["end"])
        if cues:
            job.hub.publish(change_event(project, project.apply("识别语音", [{"op": "add", "cue": cue} for cue in cues], undoable=False)))
            added += len(cues)
        project.finish_asr_block(block["idx"])
        finished += block["end"] - block["start"]
    set_stage(project, job.hub, "asr", "done")
    return {"cues": added, "device": loaded.get("device")}


def media_clock(ms: int) -> str:
    seconds = int(ms // 1000)
    return f"{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}" if seconds >= 3600 else f"{seconds // 60}:{seconds % 60:02d}"


async def recognise_range(project: Project, job: Job, settings: dict, cue_ids: list[str], start: int | None, end: int | None, *, then_translate: bool) -> dict:
    """Listen again to the time covered by some cues (or a chosen range) and replace what was there. One undo step."""
    cues = project.cues()
    chosen = [cue for cue in cues if cue["id"] in set(cue_ids)]
    if chosen:
        start, end = min(cue["start"] for cue in chosen), max(cue["end"] for cue in chosen)
    if start is None or end is None or end <= start:
        raise media.MediaError("请先选中要重新识别的字幕，或在时间轴上选一段时间。")
    wav, language = project.media_path("audio.wav"), (project.meta("languages") or {}).get("source", "ja")
    if not wav.is_file():
        await prepare(project, job, settings)
    chosen_ids = {cue["id"] for cue in chosen}
    before = max((cue["end"] for cue in cues if cue["id"] not in chosen_ids and cue["end"] <= start + 200), default=0)
    after = min((cue["start"] for cue in cues if cue["id"] not in chosen_ids and cue["start"] >= end - 200), default=media.wav_duration_ms(wav))
    listen_from, listen_to = max(before, start - 400), min(after, end + 400)
    await _load_recognizer(job, settings)
    job.update(message="重新识别这一段…", force=True)
    segments = await asyncio.to_thread(recognizer.transcribe, wav, listen_from, listen_to, language=language, prompt=settings["asr"].get("prompt", ""),
                                       cancel=job.cancel, on_progress=lambda value: job.update(progress=value * (0.5 if then_translate else 1.0)))
    peaks = np.frombuffer(project.media_path("peaks.u8").read_bytes(), dtype=np.uint8)
    fresh = segment.settle(segment.build_cues(segments, peaks=peaks, speech=project.meta("speech") or None, terms=glossary.effective(project), language=language,
                                              floor=listen_from, ceiling=listen_to), floor=before + 40 if before else 0, ceiling=after - 40)
    if not fresh:
        return {"replaced": 0, "note": "这一段没有识别到说话声，原来的字幕没有改动。"}
    change = project.apply(f"重新识别 {len(chosen) or 1} 句", [{"op": "del", "id": cue["id"]} for cue in chosen] + [{"op": "add", "cue": cue} for cue in fresh])
    job.hub.publish(change_event(project, change))
    new_ids = [cue["id"] for cue in change["upsert"]]
    if then_translate and new_ids:
        await translate_some(project, job, settings, new_ids, label="翻译重新识别的句子", base=0.5)
    return {"replaced": len(chosen), "added": len(new_ids), "ids": new_ids}


async def translate_some(project: Project, job: Job, settings: dict, cue_ids: list[str] | None, *, label: str, base: float = 0.0, undoable: bool = True) -> dict:
    if settings["translate"]["engine"] == "local" and not settings["translate"]["local"].get("endpoint") and recognizer.running():
        gpu = settings_module.gpu_info()
        if gpu is None or gpu["free_mb"] < 11000:
            recognizer.stop()                          # the translation model needs the graphics memory the recogniser holds
    local = settings["translate"]["engine"] == "local" and not settings["translate"]["local"].get("endpoint")
    if local:
        # a cancelled request would otherwise keep the model generating: stopping the server ends it at once
        job.on_cancel.append(llm.local_server.stop)
    engine = await translate.make_engine(settings, job.cancel, lambda text: job.update(message=text, force=True))
    job.update(message="正在翻译…", force=True)
    models_changed(job.hub)
    try:
        return await translate.translate_cues(project, engine, cue_ids, cancel=job.cancel, label=label, undoable=undoable,
                                              report=lambda value, text: job.update(progress=base + (1 - base) * value, message=text),
                                              on_change=lambda change: job.hub.publish(change_event(project, change)))
    finally:
        await engine.close()
        llm.local_server.last_used = time.monotonic()
        models_changed(job.hub)


async def review_some(project: Project, job: Job, settings: dict, cue_ids: list[str] | None) -> dict:
    engine = await translate.make_engine(settings, job.cancel) if settings["translate"]["engine"] == "api" else translate.Engine()
    try:
        result = await translate.review_cues(project, engine, cue_ids, cancel=job.cancel, report=lambda value, text: job.update(progress=value, message=text))
    finally:
        await engine.close()
    job.hub.publish(change_event(project, {"rev": project.meta("rev", 0), "upsert": [], "remove": []}))
    return result


async def pipeline(project: Project, job: Job, steps: list[str]) -> dict:
    """The one-click run: every requested step that still has work to do, in order."""
    settings, result = settings_module.load(), {}
    if "prepare" in steps:
        job.step("prepare")
        await prepare(project, job, settings)
    if "asr" in steps:
        job.step("asr")
        result["asr"] = await recognise(project, job, settings)
    if "translate" in steps:
        job.step("translate")
        result["translate"] = await translate_some(project, job, settings, None, label="翻译", undoable=False)
        set_stage(project, job.hub, "translate", "done")
        job.hub.publish(change_event(project, {"rev": project.meta("rev", 0), "upsert": [], "remove": []}))
    if "review" in steps and settings["translate"]["engine"] == "api" and settings["translate"].get("ai_review", True):
        job.step("review")
        result["review"] = await review_some(project, job, settings, None)
        set_stage(project, job.hub, "review", "done")
    issues = findings(project)
    result["issues"] = qc.summary(issues)
    return result


async def make_preview(project: Project, job: Job) -> dict:
    settings = settings_module.load()
    info, audio_index = project.meta("media"), project.meta("audio_index")
    plan = media.preview_plan(info, audio_index)
    if plan["mode"] == "direct":
        project.set_meta("preview", {"state": "ready", "mode": "direct"})
    else:
        project.set_meta("preview", {"state": "working", "mode": plan["mode"], "reason": plan["reason"]})
        job.hub.publish({"type": "project", "project": project.summary()})
        try:
            await asyncio.to_thread(media.make_preview, settings_module.tool(settings, "ffmpeg"), info, audio_index, project.media_path("preview.mp4"), plan,
                                    on_progress=lambda value: job.update(progress=value, message="生成预览…"), cancel=job.cancel, log_path=project.dir / "logs" / "ffmpeg.log")
        except BaseException:
            project.set_meta("preview", {"state": "failed", "mode": plan["mode"], "reason": plan["reason"]})
            raise
        project.set_meta("preview", {"state": "ready", "mode": plan["mode"], "reason": plan["reason"]})
    return project.meta("preview")
