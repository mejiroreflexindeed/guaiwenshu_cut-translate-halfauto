"""Fetching a video from an address with yt-dlp (single video, never a whole playlist)."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable

from . import settings as settings_module
from .media import Cancelled, MediaError


def fetch(url: str, directory: Path, settings: dict, report: Callable[[float, str], None], cancel: threading.Event) -> dict:
    try:
        import yt_dlp
    except ImportError as exc:
        raise MediaError("下载组件（yt-dlp）没有安装。") from exc

    def hook(status: dict) -> None:
        if cancel.is_set():
            raise yt_dlp.utils.DownloadCancelled()
        if status.get("status") == "downloading":
            total = status.get("total_bytes") or status.get("total_bytes_estimate") or 0
            done = status.get("downloaded_bytes") or 0
            report(done / total if total else 0.0, f"下载视频… {done / 1048576:.0f} MB" + (f" / {total / 1048576:.0f} MB" if total else ""))

    ffmpeg = settings_module.tool(settings, "ffmpeg")
    options = {"outtmpl": str(directory / "source.%(ext)s"), "noplaylist": True, "format": "bv*+ba/b", "merge_output_format": "mp4", "quiet": True,
               "no_warnings": True, "progress_hooks": [hook], "proxy": settings["network"].get("proxy") or None, "retries": 3, "overwrites": True}
    if ffmpeg:
        options["ffmpeg_location"] = str(Path(ffmpeg).parent)
    try:
        with yt_dlp.YoutubeDL(options) as downloader:
            info = downloader.extract_info(url, download=True)
            path = Path(downloader.prepare_filename(info))
    except yt_dlp.utils.DownloadCancelled as exc:
        raise Cancelled() from exc
    except yt_dlp.utils.DownloadError as exc:
        raise MediaError("没有下载成功。请检查地址能否在浏览器里打开；需要代理的网站请在设置里填写代理。" + str(exc)[-200:]) from exc
    if not path.is_file():                              # after merging, the extension may differ from the template's guess
        candidates = sorted(directory.glob("source.*"), key=lambda item: item.stat().st_size, reverse=True)
        if not candidates:
            raise MediaError("下载结束了，但没有得到视频文件。")
        path = candidates[0]
    return {"path": str(path), "title": info.get("title") or ""}
