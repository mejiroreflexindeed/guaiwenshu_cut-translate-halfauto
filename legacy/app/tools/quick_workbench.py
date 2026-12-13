"""Batch queue, in-window proofreading, and exports for the local desktop launcher."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from upgrade import dictionary, quality, resource_catalog, revisions, subtitles, translation
from upgrade.config import ENGINE_SETTINGS_NAME, load_app_config, load_engine_settings
from upgrade.contracts import ContractError, load_record, new_id, require_record
from upgrade.gui import run_cli
from upgrade.locks import ByteLock, ExecutorLock
from upgrade.runner import QueueRunner, load_envelope, load_project, load_task, project_dir, queue_rows, run_dir
from upgrade.source import load_source_revision, source_srt_bytes
from upgrade.stage_registry import default_registry
from upgrade.stages import ROLE_DEFAULT_IDS, ROLE_KINDS, resolve_roles
from upgrade.storage import artifact_ref, atomic_write_bytes, atomic_write_text, read_manifest, render_json, safe_join, verify_committed


VIDEO_KINDS = {"MP4 硬字幕": "mp4_burn", "MKV 软字幕": "mkv_soft"}
REVIEW_RULES = {"QC14_SOURCE_CONFLICT", "QC15_WORD_CLOCK", "QC18_TERMS", "QC19_UNCERTAIN"}


def web_link(text: str) -> str:
    parts = urlsplit(text)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None or parts.password is not None:
        raise ValueError("请填入 http 或 https 视频链接。")
    return text


def output_title(title: str, request_id: str) -> str:
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", title)
    clean = " ".join(clean.split())[:90].strip(" .")
    return f"{clean or '视频'} - {request_id[:8]}"


def _json(path: Path, default=None):
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def _review_notes(report: dict) -> dict[str, list[str]]:
    notes: dict[str, list[str]] = {}
    for issue in report["issues"]:
        if issue["rule_id"] not in REVIEW_RULES:
            continue
        observed = issue["observed"]
        correction = observed.get("source_from_visual")
        if issue["severity"] == "INFO" and not (correction or observed.get("reading_suggestions")):
            continue
        message = issue["message"]
        if correction:
            pairs = "、".join(f"{change['before']} → {change['after']}" for change in correction["changes"])
            message = f"画面纠正日文（{pairs}）"
        for cue_id in issue["cue_ids"]:
            notes.setdefault(cue_id, []).append(message)
    return notes


def _log_tail(path: Path) -> bytes:
    try:
        with path.open("rb") as handle:
            size = handle.seek(0, 2)
            handle.seek(max(0, size - 8192))
            return handle.read()
    except FileNotFoundError:
        return b""


def _log_percent(logs, started_at: str, pattern: bytes) -> str | None:
    start = datetime.fromisoformat(started_at.replace("Z", "+00:00")).timestamp()
    latest = None
    for log in logs:
        try:
            modified = log.stat().st_mtime
            if modified >= start and (not latest or modified > latest[0]):
                latest = (modified, log)
        except FileNotFoundError:
            continue
    if latest:
        matches = re.findall(pattern, _log_tail(latest[1]))
        if matches and float(matches[-1]) <= 100:
            return f"{float(matches[-1]):g}%"
    return None


def _ocr_progress(run: Path, started_at: str) -> str | None:
    for line in reversed(_log_tail(run / "events.jsonl").splitlines()):
        if b'"cloud_ocr_pages"' not in line:
            continue
        try:
            event = json.loads(line)
        except (UnicodeError, ValueError):
            continue
        if isinstance(event, dict) and event.get("event") == "cloud_ocr_pages" and event.get("timestamp", "") >= started_at:
            return f"{event['completed']}/{event['total']} 帧"
    return None


class Workbench:
    def __init__(self, root: Path, script: Path):
        self.root = Path(root)
        self.script = Path(script)
        self.config_path = self.root / "settings/app.json"

    def call(self, *args) -> dict:
        code, result = run_cli(*args)
        if code or not result.get("ok"):
            error = result.get("error") or {}
            raise ContractError(error.get("code", "PROCESS_FAILED"), error.get("message", "操作未完成"),
                                details=error.get("details") or {})
        return result["ids"]

    def state(self, request_id: str) -> dict:
        return _json(self.root / "queue/workbench" / f"{request_id}.json", {})

    def save_state(self, request_id: str, **updates) -> dict:
        directory = self.root / "queue/workbench"
        with ByteLock(directory / f"{request_id}.lock"):
            state = self.state(request_id)
            state.update(updates)
            atomic_write_text(directory / f"{request_id}.json", render_json(state))
        return state

    def preferences(self) -> dict:
        return _json(self.root / "settings/workbench.json", {})

    def save_preferences(self, **updates) -> None:
        with ByteLock(self.root / "settings/workbench.lock"):
            atomic_write_text(self.root / "settings/workbench.json", render_json({**self.preferences(), **updates}))

    def resource_paths(self) -> dict:
        config = load_app_config(self.config_path)
        declarations = resource_catalog.load_declarations(resource_catalog.resources_file_path(config))
        bindings = load_engine_settings(self.root / ENGINE_SETTINGS_NAME).get("resources") or {}
        result = {}
        for role, default in ROLE_DEFAULT_IDS.items():
            resource_id = bindings.get(role) or default
            result[role] = (resource_id, declarations.get(resource_id, {}))
        return result

    def register_path(self, role: str, path: Path) -> None:
        config = load_app_config(self.config_path)
        with ByteLock(self.root / "locks/workbench-resources.lock"):
            resource_id, previous = self.resource_paths()[role]
            if previous and previous["kind"] == ROLE_KINDS[role]:
                try:
                    resource_catalog.rebind_resource(config, resource_id, path)
                    return
                except ContractError as exc:
                    if exc.code != "RESOURCE_CHANGED":
                        raise
            declaration = resource_catalog.declare_resource(ROLE_KINDS[role], path, files=previous.get("files"))
            resource_catalog.register_resource(config, resource_id, declaration)

    def add(self, links: list[str], videos: list[Path], folder: Path, options: dict) -> tuple[list[dict], list[str]]:
        if not folder.is_absolute() or not folder.is_dir():
            raise ValueError("请先选择一个现有的输出文件夹。")
        with ByteLock(self.root / "locks/workbench-submit.lock"):
            args = ["submit", "--config", str(self.config_path), "--mode", options["mode"], "--output-directory", str(folder),
                    "--output-kind", options["kind"], "--translation-provider", options["provider"],
                    "--ocr-provider", options.get("ocr_provider", "magia")]
            if options["mode"] == "combined":
                args += ["--timing-mode", options["timing"]]
            if options["prompt"]:
                args += ["--whisper-prompt"]
            submitted, failed = [], []
            for kind, name in dict.fromkeys([("--url", line) for line in links] + [("--video", str(video)) for video in videos]):
                try:
                    value = web_link(name) if kind == "--url" else str(Path(name).resolve(strict=True))
                    submitted.append(self.call(*args, kind, value))
                except (OSError, ValueError) as exc:
                    failed.append(f"{name}: {exc}")
        if submitted:
            self.start_worker()
        return submitted, failed

    def start_worker(self) -> None:
        log = self.root / "settings/workbench-worker.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        flags = getattr(subprocess, "DETACHED_PROCESS", 0x8 if sys.platform == "win32" else 0)
        if getattr(sys, "frozen", False):
            command = [sys.executable, "--quick"]
        else:
            command = [sys.executable, "-B", "-X", "utf8", str(self.script)]
        with log.open("ab") as out:
            subprocess.Popen([*command, "--workbench-worker", str(self.root)],
                             cwd=self.root, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                             creationflags=flags, close_fds=True, start_new_session=sys.platform != "win32")

    def run_worker(self) -> None:
        try:
            with ByteLock(self.root / "locks/workbench-worker.lock"):
                config = load_app_config(self.config_path)
                engine = load_engine_settings(self.root / ENGINE_SETTINGS_NAME)
                runner = QueueRunner(self.root, config, engine, default_registry())
                summary = runner.run_queue(on_result=self._auto_export)
                if not summary["paused"]:
                    for row in self.tasks():
                        if row["status"] == "COMPLETED":
                            self._auto_export(row)
        except ContractError as exc:
            if exc.code != "EXECUTOR_BUSY":
                raise

    def tasks(self) -> list[dict]:
        rows = queue_rows(self.root)["requests"]
        for row in rows:
            row["workbench"] = self.state(row["request_id"])
            active = row["active_stage"]
            if not row["run_id"] or active not in {"INPUT", "OCR", "ASR", "TRANSLATION"}:
                continue
            project = project_dir(self.root, row["project_id"])
            run = run_dir(project, row["run_id"])
            if active != "TRANSLATION":
                started = row["stage_started_at"]
                if not started:
                    continue
                if active == "ASR":
                    logs = (run / "stages/ASR/.pending").glob("*/asr/*/process/stderr.log")
                    row["progress"] = _log_percent(logs, started, rb"\bprogress\s*=\s*(\d{1,3})%")
                elif active == "OCR":
                    row["progress"] = _ocr_progress(run, started)
                elif row["input"]["kind"] == "url":
                    logs = (project / ".pending").glob("*/logs/yt-dlp/stdout.log")
                    percent = _log_percent(logs, started, rb"\[download\]\s+(\d{1,3}(?:\.\d+)?)%")
                    row["progress"] = f"当前流 {percent}" if percent else None
                continue
            task = load_task(run)
            summary = next(stage for stage in task["stages"] if stage["name"] == "SOURCE")
            if summary["output_manifest"]:
                source_file = safe_join(project, summary["output_manifest"]["path"]).parent / "source_ref.json"
                total = (_json(source_file, {}) or {}).get("segment_count")
                checkpoint = run / "checkpoints/translation"
                signature = _json(checkpoint / "checkpoint.json", {}).get("signature")
                completed = sum(1 for path in (checkpoint / "cues").glob("*.json")
                                if signature and _json(path, {}).get("signature") == signature)
                if signature and isinstance(total, int) and 0 <= completed <= total:
                    row["progress"] = f"{completed}/{total} 条"
        return rows

    def resume(self, run_id: str | None, *, request_id: str | None = None, folder: Path | None = None, kind: str = "mp4_burn") -> None:
        if request_id:
            envelope = load_envelope(self.root, request_id)
            if folder is not None and not envelope["request"]["extensions"].get("quick_output") and not self.state(request_id).get("legacy_output"):
                if not folder.is_absolute() or not folder.is_dir() or kind not in VIDEO_KINDS.values():
                    raise ValueError("请为这项旧任务选择有效的输出文件夹和视频格式。")
                self.save_state(request_id, legacy_output={"base": str(folder.resolve()), "kind": kind})
            if envelope["status"] == "QUEUED":
                self.start_worker()
                return
        if not run_id:
            raise ValueError("该任务还没有可继续的运行记录。")
        self.call("resume", "--data-root", str(self.root), "--run", run_id)
        self.start_worker()

    def stop(self) -> None:
        self.call("queue", "stop", "--data-root", str(self.root))

    def _auto_export(self, row: dict) -> None:
        revision_id = row.get("machine_revision_id")
        if row["status"] != "COMPLETED" or not revision_id:
            return
        request_id, project_id = row["request_id"], row["project_id"]
        request = load_envelope(self.root, request_id)["request"]
        current = self.state(request_id)
        output = request["extensions"].get("quick_output") or current.get("legacy_output")
        if not output or current.get("auto_status") in {"done", "review", "error"}:
            return
        project = load_project(self.root, project_id)
        target = Path(output["base"]) / output_title(project["display_name"], request_id)
        self.save_state(request_id, folder=str(target), auto_status="exporting")
        try:
            resolved = revisions.resolve_revision(self.root, project_id, revision_id)
            parent = project_dir(self.root, project_id)
            report = self.report(parent, resolved)
            review_count = len(_review_notes(report))
            self.export_pair(project_id, resolved, resolved["manifest"]["source_revision_id"], target / "字幕")
            if quality.required_translation_review(report):
                self.save_state(request_id, auto_status="review", review_count=review_count)
                return
            self.export(project_id, revision_id, output["kind"], target / "视频")
            self.save_state(request_id, auto_status="done", review_count=review_count)
        except (OSError, ValueError) as exc:
            self.save_state(request_id, auto_status="error", export_error=str(exc))

    def report(self, project: Path, resolved: dict) -> dict:
        return load_record("QualityReport", safe_join(project, f"{resolved['directory']}/quality.json"))

    def export(self, project: str, revision: str, kind: str, target: Path) -> None:
        if not (target / "manifest.json").is_file():
            self.call("export", "--data-root", str(self.root), "--project", project, "--revision", revision,
                      "--kind", kind, "--destination", str(target))
        manifest = read_manifest(target, "ExportManifest")
        if (manifest["project_id"], manifest["revision_id"], manifest["kind"], manifest["status"]) != (project, revision, kind, "COMMITTED"):
            raise ValueError("目标文件夹里已有其他版本的输出。")
        verify_committed(target, manifest["output_refs"])

    def export_pair(self, project_id: str, resolved: dict, source_id: str, target: Path) -> None:
        self.export(project_id, resolved["revision_id"], "subtitles", target)
        manifest = read_manifest(target, "ExportManifest")
        chinese = next((target / ref["path"] for ref in manifest["output_refs"] if Path(ref["path"]).suffix.lower() == ".srt"), None)
        if chinese is None:
            raise ValueError("请使用 SRT 校对稿输出中日字幕。")
        project = project_dir(self.root, project_id)
        source = load_source_revision(project, source_id)
        if source["record"]["media_id"] != resolved["media_id"]:
            raise ValueError("日文和中文属于不同的视频。")
        segments = source["segment_set"]["segments"]
        chinese_times = [(cue["start_ms"], cue["end_ms"]) for cue in subtitles.parse_view(chinese.read_bytes(), "srt")["cues"]]
        if chinese_times != [(cue["start_ms"], cue["end_ms"]) for cue in segments]:
            raise ValueError("中日字幕的时间轴不一致。")
        destination = target / "source.ja.srt"
        data = source_srt_bytes(segments)
        try:
            with destination.open("xb") as out:
                out.write(data)
        except FileExistsError:
            if destination.read_bytes() != data:
                raise ValueError("目标文件夹已有不同的日文字幕。")

    def review(self, row: dict) -> dict:
        state = self.state(row["request_id"])
        project_id = row["project_id"]
        project = project_dir(self.root, project_id)
        machine = revisions.resolve_revision(self.root, project_id, row["machine_revision_id"])
        base_source_id = machine["manifest"]["source_revision_id"]
        source_id = state.get("source_revision_id", base_source_id)
        target_id = state.get("review_revision_id", machine["revision_id"])
        resolved = revisions.resolve_revision(self.root, project_id, target_id)
        source = load_source_revision(project, source_id)
        view = subtitles.parse_view(safe_join(project, resolved["subtitle_files"]["srt"]["path"]).read_bytes(), "srt")
        if view["problems"]:
            raise ValueError("这份中文字幕有格式错误。")
        japanese = source["segment_set"]["segments"]
        if [(j["start_ms"], j["end_ms"]) for j in japanese] != [(z["start_ms"], z["end_ms"]) for z in view["cues"]]:
            raise ValueError("中日字幕的时间轴不一致，无法逐行打开。")
        report = self.report(project, machine)
        reasons = _review_notes(report)
        required = quality.required_translation_review(report)
        base_source = source if source_id == base_source_id else load_source_revision(project, base_source_id)
        cue_ids = {segment["index"]: segment["cue_id"] for segment in base_source["segment_set"]["segments"]}
        items = []
        for j, z in zip(japanese, view["cues"]):
            cue_id = cue_ids.get(j["index"])
            flags = translation.structural_review_flags(j["source_text"], z["text"])
            notes = list(reasons.get(cue_id, []))
            for flag in flags:
                note = translation.STRUCTURAL_REVIEW_REASONS[flag]
                if not any(note in text for text in notes):
                    notes.insert(0, note)
            items.append({"index": j["index"], "start_ms": j["start_ms"], "end_ms": j["end_ms"], "ja": j["source_text"], "zh": z["text"],
                          "reasons": notes, "required": bool(flags) or cue_id in required})
        if state.get("review_revision_id"):
            for item in items:
                item["required"] = item["index"] in state.get("required_indices", [])
                item["reasons"] = state.get("remaining_reasons", {}).get(str(item["index"]), [])
        return {"request_id": row["request_id"], "project_id": project_id, "media_id": resolved["media_id"], "source_id": source_id,
                "target_id": target_id, "items": items, "title": row["display_name"], "machine": machine["revision_id"]}

    def save_review(self, review: dict, edited: list[dict]) -> dict:
        project, media_id = review["project_id"], review["media_id"]
        root_project = project_dir(self.root, project)
        config = load_app_config(self.config_path)
        rows = [dict(row) for row in edited]
        old = {row["index"]: row for row in review["items"]}
        changed = [row for row in rows if row["ja"] != old[row["index"]]["ja"]]
        to_translate = [row for row in changed if row["zh"] == old[row["index"]]["zh"]]
        if any(not row["ja"].strip() or not row["zh"].strip() for row in rows):
            raise ValueError("每行都需要日文和中文。")
        if not changed and all(row["zh"] == old[row["index"]]["zh"] for row in rows):
            return review
        source_id = review["source_id"]
        for row in rows:
            previous = old[row["index"]]
            if row["ja"] != previous["ja"] or row["zh"] != previous["zh"]:
                flags = translation.structural_review_flags(row["ja"], row["zh"])
                row.update(required=bool(flags), reasons=[translation.STRUCTURAL_REVIEW_REASONS[flag] for flag in flags])
        if changed:
            with (ExecutorLock(self.root) if to_translate else nullcontext()) as lock:
                session = revisions.create_session(self.root, project, source_id, "srt")
                editable = safe_join(root_project, session["edit_relative_path"])
                atomic_write_bytes(editable, subtitles.render_srt_bytes([(item["start_ms"], item["end_ms"], item["ja"]) for item in rows]))
                source = revisions.import_revision(self.root, project, media_id, editable, "source", session_id=session["session_id"],
                                                   rule_config=config["quality"])
                source_id = source["revision_id"]
                if to_translate:
                    self._translate_edited(config, review, source_id, root_project, editable.parent, to_translate, lock.owner_token)
        session = revisions.create_session(self.root, project, review["target_id"], "srt")
        editable = safe_join(root_project, session["edit_relative_path"])
        atomic_write_bytes(editable, subtitles.render_srt_bytes([(item["start_ms"], item["end_ms"], item["zh"]) for item in rows]))
        target = revisions.import_revision(self.root, project, media_id, editable, "review", session_id=session["session_id"],
                                           rule_config=config["quality"])
        self.save_state(review["request_id"], source_revision_id=source_id, review_revision_id=target["revision_id"],
                        required_indices=[row["index"] for row in rows if row["required"]],
                        remaining_reasons={str(row["index"]): row["reasons"] for row in rows if row["reasons"]})
        return {**review, "source_id": source_id, "target_id": target["revision_id"], "items": rows}

    def _translate_edited(self, config: dict, review: dict, source_id: str, project: Path, folder: Path, changed: list[dict],
                          owner_token: str) -> None:
        by_index = {item["index"]: item for item in changed}
        source = load_source_revision(project, source_id)["segment_set"]
        selected = [dict(row, index=position) for position, row in enumerate(
            (item for item in source["segments"] if item["index"] in by_index), 1)]
        projection = {**source, "segments": selected, "extensions": {**source["extensions"], "scope": "selected_retranslation"}}
        require_record("SegmentSet", projection)
        selection_file = folder / "retranslation-input.json"
        atomic_write_text(selection_file, render_json(projection))
        original_job = load_envelope(self.root, review["request_id"])["request"]
        engine = load_engine_settings(self.root / ENGINE_SETTINGS_NAME)
        original_provider = original_job["config_snapshot"]["engine_settings"].get("translation", {}).get("provider", "sakura")
        engine["translation"] = {**(engine.get("translation") or {}), "provider": original_provider}
        prepared = dictionary.prepare_for_request(self.root, engine, accept_warnings=False)
        from upgrade.config import build_config_snapshot

        refs = original_job["resource_refs"]
        snapshot = build_config_snapshot(config, engine, dictionary_revision_id=prepared["revision_id"], resource_refs=refs,
                                         accepted_dictionary_warnings=prepared["accepted_ids"])
        roles = resolve_roles(config, {"config_snapshot": snapshot, "resource_refs": refs}, ["translation_engine", "translation_model"]) if original_provider == "sakura" else {}
        retranslation = {"run_id": new_id(), "source_revision_id": source_id, "segments_ref": artifact_ref(project, selection_file),
                         "config_snapshot": snapshot, "checkpoint_dir": str(folder / "retranslation-checkpoints")}
        out = folder / "retranslation"
        runtime = translation.TranslationRuntime(project, self.root, out, roles, owner_token, capability_id=config["defaults"]["gpu_profile"])
        result = translation.translate(retranslation, runtime=runtime)
        translated = load_record("TranslationSet", out / result["translations_ref"]["path"])
        target = {row["cue_id"]: row for row in translated["records"]}
        for row, segment in zip(changed, selected):
            record = target[segment["cue_id"]]
            row["zh"] = record["target_text"]
            reasons = [translation.STRUCTURAL_REVIEW_REASONS[flag] for flag in record["flags"] if flag in translation.STRUCTURAL_REVIEW_REASONS]
            row.update(required=bool(reasons), reasons=reasons)

    def preview(self, review: dict, at_ms: int) -> Path:
        project = project_dir(self.root, review["project_id"])
        output = project / "reviews/previews" / f"{review['media_id']}-{at_ms}"
        frames = _json(output / "frames.json")
        if not frames:
            output.parent.mkdir(parents=True, exist_ok=True)
            frames = self.call("review", "frames", "--data-root", str(self.root), "--project", review["project_id"],
                               "--revision", review["target_id"], "--at-ms", str(at_ms), "--destination", str(output))
        return output / frames["frames"][-1]["file"]

    def export_review(self, review: dict, folder: Path, kind: str, confirmed: bool) -> Path:
        if any(item["required"] for item in review["items"]) and not confirmed:
            raise ValueError("还有明显异常的字幕行，请先校对。")
        project, revision = review["project_id"], review["target_id"]
        state = self.state(review["request_id"])
        target = Path(state["folder"]) if state.get("folder") else folder / output_title(review["title"], review["request_id"])
        resolved = revisions.resolve_revision(self.root, project, revision)
        if confirmed:
            actual_format = "ass" if kind == "mp4_burn" and "ass" in resolved["subtitle_files"] else "srt"
            revisions.attest_revision(self.root, project, revision, ["text", "timing"], fmt=actual_format)
        target = target / f"交付-{revision[:8]}-{kind}"
        self.export_pair(project, resolved, review["source_id"], target / "字幕")
        self.export(project, revision, kind, target / "视频")
        self.save_state(review["request_id"], folder=str(target.parent), delivered_folder=str(target))
        self.save_preferences(kind=kind)
        return target
