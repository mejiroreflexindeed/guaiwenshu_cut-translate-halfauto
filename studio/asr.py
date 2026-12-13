"""Talks to the recognition process (see asr_worker.py): starts it on demand, keeps the model warm for repeated
single-sentence work, and stops it to free graphics memory or to cancel."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Iterator

from . import paths, procs
from .media import HIDDEN, Cancelled, MediaError


class Recognizer:
    def __init__(self) -> None:
        self.process: subprocess.Popen | None = None
        self.loaded: dict = {}
        self.lock = threading.Lock()             # one request at a time
        self.last_used = 0.0
        self.log_path = paths.app_data() / "logs" / "recognition.log"

    # ---- process
    def _start(self) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["PYTHONPATH"] = str(paths.REPO_DIR) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        python = sys.executable.replace("pythonw.exe", "python.exe")
        self.process = procs.adopt(subprocess.Popen([python, "-X", "utf8", "-m", "studio.asr_worker"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                    stderr=open(self.log_path, "ab"), text=True, encoding="utf-8", cwd=str(paths.REPO_DIR), env=env,
                                                    creationflags=HIDDEN))
        self.loaded = {}
        self._read(("ready",))

    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def stop(self) -> None:
        """Ends the process at once: used to cancel and to hand the graphics memory to another model."""
        process, self.process, self.loaded = self.process, None, {}
        if process is not None and process.poll() is None:
            process.kill()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass

    def _send(self, command: dict) -> None:
        assert self.process is not None and self.process.stdin is not None
        self.process.stdin.write(json.dumps(command, ensure_ascii=False) + "\n")
        self.process.stdin.flush()

    def _events(self, cancel: threading.Event | None) -> Iterator[dict]:
        process = self.process
        while True:
            line = process.stdout.readline() if process is not None and process.stdout is not None else ""
            if not line:
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                self.process, self.loaded = None, {}
                raise MediaError(f"识别进程意外退出了，可以重试。详细记录在 {self.log_path}")
            try:
                event = json.loads(line)
            except ValueError:
                continue                           # a library printed something that is not ours
            if event.get("event") == "error":
                raise MediaError(event.get("message") or "识别出错")
            yield event

    def _read(self, names: tuple[str, ...], cancel: threading.Event | None = None, on_event: Callable[[dict], None] | None = None) -> dict:
        for event in self._events(cancel):
            if event["event"] in names:
                return event
            if on_event:
                on_event(event)
        raise MediaError("识别进程没有回应")

    # ---- requests
    def ensure(self, model: str, device: str = "auto", cancel: threading.Event | None = None) -> dict:
        """Make sure the worker runs with this model loaded. Returns {device, compute}."""
        with self.lock:
            self.last_used = time.monotonic()
            if self.running() and self.loaded.get("model") == model:
                return self.loaded
            if not self.running():
                self._start()
            self._send({"cmd": "load", "model": model, "device": device})
            self.loaded = self._read(("loaded",), cancel)
            return self.loaded

    def speech_map(self, wav: Path, cancel: threading.Event | None = None, on_progress: Callable[[float], None] | None = None) -> list[list[int]]:
        with self.lock:
            self._send({"cmd": "vad", "wav": str(wav)})
            event = self._read(("vad",), cancel, lambda item: on_progress(item["value"]) if on_progress and item["event"] == "vad_progress" else None)
            return event["speech"]

    def transcribe(self, wav: Path, start_ms: int, end_ms: int, *, language: str, prompt: str = "", cancel: threading.Event | None = None,
                   on_progress: Callable[[float], None] | None = None) -> list[dict]:
        """Recognise [start, end) of the audio. Returns the recogniser's segments with times on the project clock."""
        with self.lock:
            request_id = uuid.uuid4().hex[:8]
            self._send({"cmd": "transcribe", "id": request_id, "wav": str(wav), "start": start_ms, "end": end_ms, "language": language, "prompt": prompt})
            segments: list[dict] = []

            def collect(event: dict) -> None:
                if event.get("id") == request_id and event["event"] == "segment":
                    segments.append(event["segment"])
                    if on_progress:
                        on_progress(event["progress"])
            self._read(("done",), cancel, collect)
            return segments


recognizer = Recognizer()
