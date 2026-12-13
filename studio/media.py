"""Everything that touches FFmpeg: probing, the recognition audio, waveform peaks, the preview file, encoders.

One time base is used everywhere in the program: milliseconds from the first displayed video frame (or from the
start of the audio when there is no picture). Streams that start earlier or later are aligned to it here, once.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
import wave
from pathlib import Path
from typing import Callable

import numpy as np

HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ASR_RATE = 16000
PEAK_WINDOW = 160                     # samples per peak value: 10 ms
BROWSER_VIDEO = {"h264", "vp8", "vp9", "av1"}
BROWSER_AUDIO = {"aac", "mp3", "opus", "vorbis", "flac"}
Progress = Callable[[float], None]


class MediaError(Exception):
    """A problem the user can act on; the message is shown as it is."""


class Cancelled(Exception):
    pass


def _number(value, default=None):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _rate(text: str | None) -> float | None:
    try:
        top, bottom = (text or "").split("/")
        return float(top) / float(bottom) if float(bottom) else None
    except ValueError:
        return None


def probe(ffprobe: str, path: str | Path) -> dict:
    """What is in the file, with every time already expressed against the program's zero."""
    if not ffprobe:
        raise MediaError("没有找到 ffprobe，请在设置里指定 FFmpeg。")
    done = subprocess.run([ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
                          capture_output=True, creationflags=HIDDEN)
    if done.returncode:
        raise MediaError("这个文件无法读取，可能不是视频或音频文件，或者文件已损坏。")
    raw = json.loads(done.stdout.decode("utf-8", "replace"))
    fmt, streams = raw.get("format", {}), raw.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")), None)
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    if video is None and not audios:
        raise MediaError("这个文件里没有画面也没有声音。")
    format_start = _number(fmt.get("start_time"), 0.0) or 0.0
    zero = _number(video.get("start_time"), format_start) if video else min([_number(a.get("start_time"), format_start) for a in audios] or [format_start])
    info: dict = {"path": str(path), "container": fmt.get("format_name", ""), "size": int(_number(fmt.get("size"), 0) or 0),
                  "format_start": format_start, "zero": zero, "video": None, "audio": [], "subtitles": []}
    length = _number(fmt.get("duration"), 0.0) or 0.0
    # Matroska stores where the last frame ends on the file's own clock, other containers how long the content is
    end = length if "matroska" in fmt.get("format_name", "") and length > format_start else format_start + length
    if video:
        rotation = 0
        for side in video.get("side_data_list", []) or []:
            if "rotation" in side:
                rotation = int(round(float(side["rotation"]))) % 360
        if not rotation and (video.get("tags") or {}).get("rotate"):
            rotation = int(video["tags"]["rotate"]) % 360
        width, height = int(video.get("width") or 0), int(video.get("height") or 0)
        sar = _rate((video.get("sample_aspect_ratio") or "1:1").replace(":", "/")) or 1.0
        display_w, display_h = int(round(width * sar / 2) * 2), height
        if rotation in (90, 270):
            display_w, display_h = display_h, display_w
        pix_fmt = video.get("pix_fmt") or ""
        info["video"] = {"index": video["index"], "codec": video.get("codec_name"), "width": width, "height": height,
                         "display_width": display_w, "display_height": display_h, "rotation": rotation,
                         "fps": _rate(video.get("avg_frame_rate")) or _rate(video.get("r_frame_rate")) or 0.0, "pix_fmt": pix_fmt,
                         "hdr": video.get("color_transfer") in ("smpte2084", "arib-std-b67"), "start": zero}
    for stream in audios:
        tags = stream.get("tags") or {}
        info["audio"].append({"index": stream["index"], "codec": stream.get("codec_name"), "channels": int(stream.get("channels") or 0),
                              "sample_rate": int(_number(stream.get("sample_rate"), 0) or 0), "language": tags.get("language", ""),
                              "title": tags.get("title", ""), "start": _number(stream.get("start_time"), format_start),
                              "default": bool(stream.get("disposition", {}).get("default"))})
    for stream in streams:
        if stream.get("codec_type") == "subtitle":
            tags = stream.get("tags") or {}
            info["subtitles"].append({"index": stream["index"], "codec": stream.get("codec_name"), "language": tags.get("language", ""), "title": tags.get("title", "")})
    info["duration_ms"] = max(0, int(round((end - zero) * 1000)))
    return info


def default_audio(info: dict) -> int | None:
    """The track to recognise: Japanese if marked, else the default, else the first. The user can change it."""
    tracks = info["audio"]
    if not tracks:
        return None
    for test in (lambda t: t["language"].lower() in ("jpn", "ja", "jp"), lambda t: t["default"], lambda t: True):
        for track in tracks:
            if test(track):
                return track["index"]
    return tracks[0]["index"]


def preview_plan(info: dict, audio_index: int | None) -> dict:
    """How the built-in player gets a file it can play: the original, a quick repack, or a lighter copy."""
    video = info["video"]
    if video is None:
        return {"mode": "transcode", "reason": "只有声音，生成带黑色画面的预览"}
    audio = next((a for a in info["audio"] if a["index"] == audio_index), None)
    name = Path(info["path"]).suffix.lower()
    codecs_ok = video["codec"] in BROWSER_VIDEO and video["pix_fmt"] in ("yuv420p", "yuvj420p") and (audio is None or audio["codec"] in BROWSER_AUDIO)
    frame = 1.0 / video["fps"] if video["fps"] else 0.04
    aligned = abs(info["zero"] - info["format_start"]) < frame / 2 and (audio is None or abs((audio["start"] or 0) - info["zero"]) < 0.06)
    first_track = audio is None or audio["index"] == info["audio"][0]["index"]
    if not codecs_ok:
        return {"mode": "transcode", "reason": "播放器不支持这种编码"}
    if not aligned:
        return {"mode": "transcode", "reason": "画面和声音的起点不一致"}
    if video["rotation"] or video["height"] > 1440:
        return {"mode": "transcode", "reason": "画面较大或带旋转，生成更流畅的预览"}
    container_ok = (name in (".mp4", ".m4v", ".mov") and video["codec"] in ("h264", "av1")) or (name == ".webm" and video["codec"] in ("vp8", "vp9", "av1"))
    if container_ok and first_track:
        return {"mode": "direct", "reason": ""}
    if video["codec"] == "h264" and (audio is None or audio["codec"] in ("aac", "mp3")):
        return {"mode": "remux", "reason": "换一种封装，不重新编码"}
    return {"mode": "transcode", "reason": "播放器不支持这种封装"}


def audio_align_filters(info: dict, audio_index: int) -> list[str]:
    """Filters that put the audio's first sample at the program's zero (first video frame)."""
    audio = next(a for a in info["audio"] if a["index"] == audio_index)
    if info["video"] is None:
        return []
    lead = info["zero"] - (audio["start"] if audio["start"] is not None else info["format_start"])
    if lead > 0.0005:                       # sound starts before the picture: drop the part before the first frame
        return [f"atrim=start={lead:.6f}", "asetpts=PTS-STARTPTS"]
    return ["aresample=async=1:first_pts=0"]  # sound starts later: pad silence up to its first sample


def run_ffmpeg(command: list[str], *, duration_ms: int = 0, on_progress: Progress | None = None, cancel: threading.Event | None = None,
               cwd: str | None = None, log_path: Path | None = None) -> None:
    """Run FFmpeg to completion. Progress is the encoded position over the known duration; cancelling kills only this process."""
    command = [command[0], "-hide_banner", "-nostdin", "-nostats", "-progress", "pipe:1", *command[1:]]
    log_handle = open(log_path, "ab") if log_path else subprocess.DEVNULL
    try:
        from . import procs
        process = procs.adopt(subprocess.Popen(command, stdout=subprocess.PIPE, stderr=log_handle if log_path else subprocess.PIPE, cwd=cwd, creationflags=HIDDEN))
    except OSError as exc:
        raise MediaError(f"无法启动 FFmpeg：{exc}") from exc
    tail: list[bytes] = []

    def read_progress() -> None:
        for raw in process.stdout:                               # type: ignore[union-attr]
            line = raw.decode("ascii", "replace").strip()
            if line.startswith("out_time_us=") and on_progress and duration_ms:
                value = _number(line.split("=", 1)[1])
                if value is not None and value >= 0:
                    on_progress(min(0.999, value / 1000.0 / duration_ms))

    def read_errors() -> None:
        for raw in process.stderr:                               # type: ignore[union-attr]
            tail.append(raw)
            del tail[:-30]
    readers = [threading.Thread(target=read_progress, daemon=True)]
    if not log_path:
        readers.append(threading.Thread(target=read_errors, daemon=True))
    for reader in readers:
        reader.start()
    try:
        while process.poll() is None:
            if cancel is not None and cancel.is_set():
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                raise Cancelled()
            time.sleep(0.1)
        for reader in readers:
            reader.join(timeout=2)
    finally:
        if log_path:
            log_handle.close()                                    # type: ignore[union-attr]
    if process.returncode:
        detail = b"".join(tail).decode("utf-8", "replace")[-600:] if tail else (f"详见日志 {log_path}" if log_path else "")
        raise MediaError(f"FFmpeg 没有完成这一步（退出码 {process.returncode}）。{detail}")
    if on_progress:
        on_progress(1.0)


def extract_audio(ffmpeg: str, info: dict, audio_index: int, target: Path, **run) -> None:
    """16 kHz mono PCM for recognition and the waveform, aligned to the program's zero."""
    partial = target.with_suffix(".part.wav")
    filters = audio_align_filters(info, audio_index)
    command = [ffmpeg, "-y", "-i", info["path"], "-map", f"0:{audio_index}", "-vn", "-sn", "-dn"]
    if filters:
        command += ["-af", ",".join(filters)]
    command += ["-ac", "1", "-ar", str(ASR_RATE), "-c:a", "pcm_s16le", "-f", "wav", str(partial)]
    try:
        run_ffmpeg(command, duration_ms=info["duration_ms"], **run)
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)


def make_peaks(wav: Path, target: Path) -> None:
    """One byte per 10 ms: the loudest sample in that window. Two hours of audio is about 700 KB."""
    values = []
    with wave.open(str(wav), "rb") as source:
        while True:
            data = source.readframes(PEAK_WINDOW * 4096)
            if not data:
                break
            samples = np.frombuffer(data, dtype=np.int16)
            usable = len(samples) - len(samples) % PEAK_WINDOW
            if usable:
                block = np.abs(samples[:usable].reshape(-1, PEAK_WINDOW).astype(np.int32)).max(axis=1)
                values.append(np.minimum(255, block // 128).astype(np.uint8))
    target.write_bytes(b"".join(value.tobytes() for value in values))


def wav_duration_ms(wav: Path) -> int:
    with wave.open(str(wav), "rb") as source:
        return int(source.getnframes() * 1000 / source.getframerate())


_nvenc: dict[str, bool] = {}


def nvenc_available(ffmpeg: str) -> bool:
    """True when this FFmpeg and this graphics card can really encode H.264 (tested once with a tiny encode)."""
    if ffmpeg not in _nvenc:
        try:
            done = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=black:s=320x240:r=30", "-frames:v", "5",
                                   "-c:v", "h264_nvenc", "-f", "null", "-"], capture_output=True, timeout=20, creationflags=HIDDEN)
            _nvenc[ffmpeg] = done.returncode == 0
        except (OSError, subprocess.SubprocessError):
            _nvenc[ffmpeg] = False
    return _nvenc[ffmpeg]


def video_encoder_args(ffmpeg: str, *, preview: bool, prefer: str = "auto") -> list[str]:
    use_gpu = prefer != "cpu" and nvenc_available(ffmpeg)
    if preview:
        return (["-c:v", "h264_nvenc", "-preset", "p3", "-rc", "vbr", "-cq", "30", "-b:v", "0"] if use_gpu
                else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "27"]) + ["-g", "30", "-bf", "0"]
    return (["-c:v", "h264_nvenc", "-preset", "p6", "-rc", "vbr", "-cq", "20", "-b:v", "0"] if use_gpu
            else ["-c:v", "libx264", "-preset", "medium", "-crf", "18"])


def make_preview(ffmpeg: str, info: dict, audio_index: int | None, target: Path, plan: dict, **run) -> None:
    """The file the built-in player shows. Its clock starts at the program's zero, like every subtitle time."""
    partial = target.with_name(target.stem + ".part.mp4")
    command = [ffmpeg, "-y", "-i", info["path"]]
    video = info["video"]
    try:
        if plan["mode"] == "remux":
            command += ["-map", f"0:{video['index']}"] + (["-map", f"0:{audio_index}"] if audio_index is not None else [])
            command += ["-c", "copy", "-movflags", "+faststart", str(partial)]
        elif video is None:
            command = [ffmpeg, "-y", "-f", "lavfi", "-i", "color=c=0x16181d:s=640x360:r=10", "-i", info["path"], "-map", "0:v", "-map", f"1:{audio_index}",
                       "-shortest", *video_encoder_args(ffmpeg, preview=True), "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(partial)]
        else:
            command += ["-map", f"0:{video['index']}", "-vf", "setpts=PTS-STARTPTS,scale=-2:'min(720,ih)':flags=bilinear,format=yuv420p",
                        "-fps_mode", "passthrough", *video_encoder_args(ffmpeg, preview=True)]
            if audio_index is not None:
                command += ["-map", f"0:{audio_index}", "-af", ",".join(audio_align_filters(info, audio_index) + ["aresample=48000"]),
                            "-c:a", "aac", "-b:a", "128k", "-ac", "2"]
            command += ["-movflags", "+faststart", str(partial)]
        run_ffmpeg(command, duration_ms=info["duration_ms"], **run)
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)


def read_wav(wav: Path, start_ms: int, end_ms: int) -> np.ndarray:
    """A slice of the recognition audio as float32 in [-1, 1]."""
    with wave.open(str(wav), "rb") as source:
        rate = source.getframerate()
        first = max(0, min(source.getnframes(), int(start_ms * rate / 1000)))
        last = max(first, min(source.getnframes(), int(end_ms * rate / 1000)))
        source.setpos(first)
        data = source.readframes(last - first)
    return np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0


def grab_frame(ffmpeg: str, source: str, at_ms: int, target: Path, *, zero: float = 0.0, filters: str | None = None, cwd: str | None = None) -> None:
    """One frame at a program time, optionally through a filter (used to check burned-in subtitles)."""
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{max(0.0, at_ms / 1000.0):.3f}", "-i", source, "-frames:v", "1"]
    if filters:
        command += ["-vf", filters]
    done = subprocess.run(command + [str(target)], capture_output=True, cwd=cwd, creationflags=HIDDEN)
    if done.returncode or not target.is_file():
        raise MediaError("无法截取这一帧。" + done.stderr.decode("utf-8", "replace")[-300:])
