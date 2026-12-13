"""Sample the selected video stream on the project clock and recognize screen text with DeepSeek."""
from __future__ import annotations

import io
import re
import tempfile
from pathlib import Path

from upgrade import deepseek, media
from upgrade.contracts import ContractError, SCHEMA_VERSION, new_id, parse_json_text, require_record, sha256_file, utc_now
from upgrade.recognition import resolve_file_ref
from upgrade.storage import artifact_ref, atomic_write_text, render_json
from upgrade.translation import remote_reference

VERSION = 2
STEP_MS = 500
BATCH = 12
_BOX = re.compile(r"<[|｜](box|det)[|｜]>\s*[\d.,\[\]\s-]+\s*<[|｜]/\1[|｜]>", re.IGNORECASE)
_REF = re.compile(r"<[|｜]ref[|｜]>(.*?)<[|｜]/ref[|｜]>", re.IGNORECASE | re.DOTALL)
_MARKER = re.compile(r"<[|｜]/?(?:ref|box|det)[|｜]>", re.IGNORECASE)


def plain_text(raw: str) -> str:
    """Keep recognized words, including text inside official grounded reference tags."""
    parts = _REF.split(_BOX.sub("", raw))
    lines = [parts[0].strip()]
    for i in range(1, len(parts), 2):
        reference, following = parts[i].strip(), parts[i + 1].strip()
        # Some grounded blocks name a layout class and put the actual words after the box.
        if not following or reference not in ("text", "title", "caption", "table", "image", "figure"):
            if reference and reference != following:
                lines.append(reference)
        if following:
            lines.append(following)
    result = "\n".join(line for line in lines if line)
    if _MARKER.search(result):
        raise ContractError("PROCESS_FAILED", "DeepSeek OCR 返回了不完整的位置标记，原始识别结果已保存在任务检查点。")
    return result


def provider(settings: dict) -> str:
    selected = settings.get("provider", "magia")
    if selected not in ("magia", "deepseek"):
        raise ContractError("CONFIG_UNSUPPORTED_COMMAND", "ocr.provider must be magia or deepseek")
    return selected


def _pdf(paths: list[Path]) -> bytes:
    try:
        from PIL import Image
    except ImportError as exc:
        raise ContractError("CAPABILITY_MISSING", "DeepSeek 画面识别需要 Pillow。") from exc
    images = []
    try:
        for path in paths:
            with Image.open(path) as image:
                images.append(image.convert("RGB"))
        with io.BytesIO() as output:
            images[0].save(output, "PDF", save_all=True, append_images=images[1:], quality=94, resolution=144)
            return output.getvalue()
    finally:
        for image in images:
            image.close()


def _recognize_batch(digests, frames, key, cancel):
    try:
        response_id, texts = deepseek.ocr_pages(_pdf([frames[d] for d in digests]), len(digests), key, cancel=cancel)
    except ContractError as exc:
        smaller_file = exc.details.get("kind") == "deepseek_ocr_timeout" or exc.details.get("http_status") in (413, 504)
        if len(digests) == 1 or not smaller_file:
            raise
        half = len(digests) // 2
        yield from _recognize_batch(digests[:half], frames, key, cancel)
        yield from _recognize_batch(digests[half:], frames, key, cancel)
        return
    yield response_id, zip(digests, texts)


def _events(rows: list[dict], duration: int) -> list[dict]:
    events = []
    for row in rows:
        start, text = row["at_ms"], row["text"]
        if not text or start >= duration:
            continue
        end = min(start + STEP_MS, duration)
        if events and events[-1]["end_ms"] == start and events[-1]["text"] == text:
            events[-1]["end_ms"] = end
        else:
            index = len(events)
            events.append({"id": f"ocr-{index + 1:06d}", "ordinal": index, "start_ms": start, "end_ms": end, "text": text,
                           "score": None, "score_kind": None, "boxes": None, "frame_refs": [], "boundary_evidence": "sampled_frames", "flags": []})
    return events


def recognize(ctx, prepared: dict, record: dict, roi: dict, runtime: media.MediaRuntime) -> dict:
    key = deepseek.require_key(ctx.data_root)
    selection = prepared["video_for_review"]
    source = resolve_file_ref(selection["ref"], ctx.project_dir)
    if sha256_file(source) != selection["ref"]["sha256"]:
        raise ContractError("MEDIA_CHANGED", "用于画面识别的视频已改变。")
    index = record["selected_video_stream"] if selection["kind"] == "original" else "v:0"
    executable = media.resource_executable(runtime.ffmpeg, ("ffmpeg.exe", "ffmpeg"))
    require_record("ROI", roi)
    left, top, right, bottom = (roi[k] for k in ("left", "top", "right", "bottom"))
    filters = ["setpts=PTS-STARTPTS", "fps=2:start_time=0:round=up:eof_action=pass"]
    if (left, top, right, bottom) != (0, 0, 1, 1):
        filters.append(f"crop=iw*{right-left}:ih*{bottom-top}:iw*{left}:ih*{top}")
    filters.append("scale=w='min(1600,iw)':h=-2")
    # Raw pages are reusable even when parsing or subtitle generation changes.
    cache = ctx.run_dir / "checkpoints" / "deepseek-ocr-v1"
    rows, cached = [], {}
    duration = record["duration_ms"]
    with tempfile.TemporaryDirectory(prefix="ocr-", dir=ctx.attempt_dir) as temp:
        frames = Path(temp)
        media.run_tool(executable, ["-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(source), "-map", f"0:{index}", "-an",
                                    "-vf", ",".join(filters), "-q:v", "2", "-start_number", "0", str(frames / "frame-%08d.jpg")],
                       log_dir=runtime.log_dir, label="ocr-frames", runtime=runtime)
        pending = {}
        for i, frame in enumerate(sorted(frames.glob("frame-*.jpg"))):
            ctx.check_cancelled()
            if i * STEP_MS >= duration:
                break
            digest = sha256_file(frame)
            rows.append({"at_ms": i * STEP_MS, "sha256": digest})
            if digest in cached or digest in pending:
                continue
            path = cache / (digest + ".json")
            if path.is_file():
                item = parse_json_text(path.read_text(encoding="utf-8"))
                if isinstance(item, dict) and item.get("sha256") == digest and isinstance(item.get("text"), str) and isinstance(item.get("response_id"), str):
                    cached[digest] = item
                    continue
            pending[digest] = frame
        if not rows:
            raise ContractError("PROCESS_FAILED", "视频没有可送去 OCR 的画面。")
        keys = list(pending)
        total = len(cached) + len(keys)
        ctx.emit({"event": "cloud_ocr_pages", "completed": len(cached), "total": total})
        for start in range(0, len(keys), BATCH):
            ctx.check_cancelled()
            batch = keys[start:start + BATCH]
            for response_id, pages in _recognize_batch(batch, pending, key, ctx.cancel):
                for digest, raw in pages:
                    entry = {"sha256": digest, "text": raw, "response_id": response_id}
                    atomic_write_text(cache / (digest + ".json"), render_json(entry))
                    cached[digest] = entry
                ctx.emit({"event": "cloud_ocr_pages", "completed": len(cached), "total": total})
        ctx.check_cancelled()
    for row in rows:
        page = cached[row["sha256"]]
        row.update(raw_text=page["text"], text=plain_text(page["text"]), response_id=page["response_id"])
    audit = ctx.attempt_dir / "ocr-samples.json"
    atomic_write_text(audit, render_json({"step_ms": STEP_MS, "video_identity": selection["video_identity"], "samples": rows}))
    events = _events(rows, duration)
    issues = [] if events else [{"code": "OCR_EMPTY", "severity": "WARNING", "message": "抽取的画面中未识别到文字。", "details": {}}]
    evidence = {"schema_version": SCHEMA_VERSION, "evidence_id": new_id(), "media_id": record["media_id"],
                "engine_ref": remote_reference("deepseek-ocr"), "model_refs": [], "roi": roi, "events": events,
                "raw_refs": [artifact_ref(ctx.attempt_dir, audit)], "evidence_level": "interval_only",
                "extensions": {"adapter_version": VERSION, "engine": "deepseek-ocr", "time_resolution_ms": STEP_MS,
                               "frame_pts_status": "sampling_grid", "score_status": "unknown", "event_count": len(events),
                               "text_event_count": len(events), "visual_empty": not events, "video_sha256": selection["ref"]["sha256"],
                               "run_id": ctx.task["run_id"], "created_at": utc_now()}}
    return {"visual_evidence": require_record("VisualEvidence", evidence), "skip_reasons": [], "issues": issues}
