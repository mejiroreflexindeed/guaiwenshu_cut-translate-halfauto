"""Exports: subtitle files, a video with the subtitles burned in (MP4), or the original streams plus a subtitle track (MKV).

The burn-in uses the same ASS the preview shows. Output is written under a temporary name and only renamed when
FFmpeg has finished and the result has been checked, so a cancelled or failed export leaves nothing behind.
"""

from __future__ import annotations

import asyncio
import shutil
import uuid
from pathlib import Path

from . import media, paths, settings as settings_module, subs
from .store import Project

SUBTITLE_KINDS = {"zh.srt": ("target", "srt"), "ja.srt": ("source", "srt"), "双语.srt": ("bilingual", "srt"), "ass": (None, "ass"), "zh.vtt": ("target", "vtt")}


def output_dir(project: Project, chosen: str | None) -> Path:
    directory = Path(chosen) if chosen else project.dir / "导出"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def write_subtitles(project: Project, kinds: list[str], directory: Path) -> list[str]:
    cues, name, written = project.cues(), paths.safe_name(project.meta("name")), []
    for kind in kinds:
        mode, fmt = SUBTITLE_KINDS[kind]
        if fmt == "ass":
            text = subs.to_ass(cues, project.style(), project.meta("media"))
        elif fmt == "vtt":
            text = subs.to_vtt(cues, mode)
        else:
            text = subs.to_srt(cues, mode)
        target = paths.unique_path(directory / f"{name}.{kind}")
        target.write_text(text, encoding="utf-8-sig" if fmt == "srt" else "utf-8", newline="\r\n" if fmt == "srt" else "\n")
        written.append(str(target))
    return written


def _burn_shift_ms(info: dict) -> int:
    """FFmpeg counts time from the earliest stream; the project counts from the first video frame."""
    return int(round((info["zero"] - info["format_start"]) * 1000)) if info.get("video") else 0


async def export_video(project: Project, job, *, kind: str, height: int | None, directory: Path, encoder: str = "auto") -> dict:
    """kind: "burn" (subtitles drawn into the picture, MP4) or "soft" (streams copied, subtitle track added, MKV)."""
    settings = settings_module.load()
    ffmpeg, ffprobe = settings_module.tool(settings, "ffmpeg"), settings_module.tool(settings, "ffprobe")
    info, audio_index = project.meta("media"), project.meta("audio_index")
    source = info["path"]
    if not Path(source).is_file():
        raise media.MediaError("找不到原视频文件，它可能被移动或改名了。请在项目里重新指定原视频。")
    if not ffmpeg:
        raise media.MediaError("没有找到 FFmpeg，请在设置里指定。")
    cues, style = project.cues(), project.style()
    if not any(subs.cue_text(cue, "target") or cue["source"].strip() for cue in cues):
        raise media.MediaError("还没有字幕可以导出。")
    name = paths.safe_name(project.meta("name"))
    work = paths.app_data() / "work" / uuid.uuid4().hex[:12]
    (work / "fonts").mkdir(parents=True)
    notes: list[str] = []
    try:
        (work / "sub.ass").write_text(subs.to_ass(cues, style, info, shift_ms=_burn_shift_ms(info)), encoding="utf-8")
        for font in subs.font_files(style["font"], bold=bool(style.get("bold"))):
            shutil.copy2(font, work / "fonts" / Path(font).name)
        video = info.get("video")
        if kind == "burn":
            if video is None:
                raise media.MediaError("这个文件没有画面，不能压制硬字幕；可以导出字幕文件。")
            target = paths.unique_path(directory / f"{name}.中文字幕.mp4")
            partial = target.with_name(target.stem + ".part.mp4")
            filters = ["subtitles=sub.ass:fontsdir=fonts"]
            if height and video["display_height"] > height:
                filters.append(f"scale=-2:{height}")
            elif video["display_width"] % 2 or video["display_height"] % 2:
                filters.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")
            filters.append("format=yuv420p")
            # every frame keeps the exact time it has in the original (no rounding to an even frame rate), so picture, sound and
            # subtitles stay where they were also for files with an uneven frame rhythm
            command = [ffmpeg, "-y", "-i", source, "-map", f"0:{video['index']}", "-vf", ",".join(filters), "-fps_mode", "passthrough", "-enc_time_base", "-1",
                       *media.video_encoder_args(ffmpeg, preview=False, prefer=encoder)]
            if audio_index is not None:
                audio = next(a for a in info["audio"] if a["index"] == audio_index)
                command += ["-map", f"0:{audio_index}"] + (["-c:a", "copy"] if audio["codec"] in ("aac", "mp3") else ["-c:a", "aac", "-b:a", "192k"])
            command += ["-movflags", "+faststart", str(partial)]
            if video.get("hdr"):
                notes.append("原视频是 HDR，成片按普通动态范围编码，颜色可能偏灰。")
        else:
            target = paths.unique_path(directory / f"{name}.软字幕.mkv")
            partial = target.with_name(target.stem + ".part.mkv")
            (work / "ja.srt").write_text(subs.to_srt(cues, "source"), encoding="utf-8")
            command = [ffmpeg, "-y", "-i", source, "-i", "sub.ass", "-i", "ja.srt"]
            command += (["-map", f"0:{video['index']}"] if video else []) + (["-map", f"0:{audio_index}"] if audio_index is not None else [])
            command += ["-map", "1:0", "-map", "2:0", "-c", "copy", "-c:s:0", "ass", "-c:s:1", "srt", "-metadata:s:s:0", "language=chi", "-metadata:s:s:0", "title=中文",
                        "-metadata:s:s:1", "language=jpn", "-metadata:s:s:1", "title=日本語", "-disposition:s:0", "default", "-disposition:s:1", "0"]
            for number, font in enumerate(sorted((work / "fonts").iterdir())):     # the player needs the font to draw the styled track
                command += ["-attach", f"fonts/{font.name}", f"-metadata:s:t:{number}", "mimetype=application/x-truetype-font"]
            command.append(str(partial))
        try:
            await asyncio.to_thread(media.run_ffmpeg, command, duration_ms=info["duration_ms"], cwd=str(work), cancel=job.cancel,
                                    on_progress=lambda value: job.update(progress=value, message="正在导出视频…"), log_path=project.dir / "logs" / "export.log")
            made = media.probe(ffprobe, partial)
            if abs(made["duration_ms"] - info["duration_ms"]) > 700:
                notes.append(f"成片时长 {made['duration_ms'] / 1000:.1f} 秒，和原视频 {info['duration_ms'] / 1000:.1f} 秒不一致，请检查。")
            partial.replace(target)
        finally:
            partial.unlink(missing_ok=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return {"file": str(target), "folder": str(target.parent), "notes": notes, "encoder": "不重新编码" if kind != "burn" else "显卡" if encoder != "cpu" and media.nvenc_available(ffmpeg) else "处理器"}
