"""The recognition process: `python -m studio.asr_worker`.

It keeps one Whisper model loaded and answers JSON commands on stdin with JSON events on stdout, one per line.
Living in its own process means the interface never waits on it, a cancel is a clean kill, and stopping it gives
the graphics memory back for the translation model.

Commands: {"cmd": "load", "model", "device"} · {"cmd": "vad", "wav"} · {"cmd": "transcribe", "id", "wav", "start",
"end", "language", "prompt"} · {"cmd": "quit"}.
"""

from __future__ import annotations

import json
import os
import site
import sys
import traceback
from pathlib import Path


def emit(event: dict) -> None:
    sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def add_cuda_libraries() -> None:
    """The CUDA runtime comes as pip packages (nvidia-*); their DLL folders have to be made visible on Windows."""
    for base in [*site.getsitepackages(), site.getusersitepackages()]:
        root = Path(base) / "nvidia"
        if root.is_dir():
            for folder in root.iterdir():
                library_dir = folder / "bin"
                if library_dir.is_dir():
                    os.environ["PATH"] = str(library_dir) + os.pathsep + os.environ.get("PATH", "")
                    if hasattr(os, "add_dll_directory"):
                        os.add_dll_directory(str(library_dir))


class Worker:
    def __init__(self) -> None:
        self.model = None
        self.loaded: dict = {}

    def load(self, model: str, device: str) -> None:
        from faster_whisper import WhisperModel
        if self.model is not None and self.loaded.get("model") == model and device in ("auto", self.loaded.get("device")):
            emit({"event": "loaded", **self.loaded})
            return
        self.model = None
        attempts = [("cuda", "float16"), ("cuda", "int8_float16"), ("cpu", "int8")] if device in ("auto", "cuda") else [("cpu", "int8")]
        problems = []
        for name, compute in attempts:
            try:
                candidate = WhisperModel(model, device=name, compute_type=compute)
                if name == "cuda":      # a missing CUDA library only shows on first use: run half a second of silence through it
                    import numpy as np
                    list(candidate.transcribe(np.zeros(8000, dtype=np.float32), language="ja", beam_size=1)[0])
                self.model, self.loaded = candidate, {"model": model, "device": name, "compute": compute}
                emit({"event": "loaded", **self.loaded, "fallback": problems})
                return
            except Exception as exc:  # noqa: BLE001 - every failure here means "try the next way to run the model"
                problems.append(f"{name}/{compute}: {type(exc).__name__}: {exc}"[:300])
        emit({"event": "error", "message": "无法加载识别模型。" + " | ".join(problems)})

    def vad(self, wav: str) -> None:
        from faster_whisper.vad import VadOptions, get_speech_timestamps
        from .media import ASR_RATE, read_wav, wav_duration_ms
        total, chunk = wav_duration_ms(Path(wav)), 10 * 60 * 1000
        speech: list[list[int]] = []
        for offset in range(0, max(total, 1), chunk):
            audio = read_wav(Path(wav), offset, min(total, offset + chunk))
            for item in get_speech_timestamps(audio, VadOptions(min_silence_duration_ms=350, speech_pad_ms=120)):
                start, end = offset + item["start"] * 1000 // ASR_RATE, offset + item["end"] * 1000 // ASR_RATE
                if speech and start - speech[-1][1] < 120:
                    speech[-1][1] = end
                else:
                    speech.append([start, end])
            emit({"event": "vad_progress", "value": min(1.0, (offset + chunk) / max(total, 1))})
        emit({"event": "vad", "speech": speech, "duration_ms": total})

    def transcribe(self, request: dict) -> None:
        from .media import read_wav
        if self.model is None:
            emit({"event": "error", "id": request["id"], "message": "识别模型还没有加载。"})
            return
        start, end = int(request["start"]), int(request["end"])
        audio = read_wav(Path(request["wav"]), start, end)
        segments, info = self.model.transcribe(
            audio, language=request.get("language") or None, initial_prompt=request.get("prompt") or None, word_timestamps=True,
            vad_filter=True, vad_parameters={"min_silence_duration_ms": 500, "speech_pad_ms": 200}, condition_on_previous_text=False, beam_size=5)
        emit({"event": "info", "id": request["id"], "language": info.language, "language_probability": round(float(info.language_probability), 3)})
        length = max(1, end - start)
        for segment in segments:
            words = [{"s": start + int(round(word.start * 1000)), "e": start + int(round(word.end * 1000)), "w": word.word, "p": round(float(word.probability), 3)}
                     for word in (segment.words or [])]
            emit({"event": "segment", "id": request["id"], "progress": min(1.0, segment.end * 1000 / length), "segment": {
                "start": start + int(round(segment.start * 1000)), "end": start + int(round(segment.end * 1000)), "text": segment.text.strip(), "words": words,
                "logprob": round(float(segment.avg_logprob), 3), "no_speech": round(float(segment.no_speech_prob), 3),
                "ratio": round(float(segment.compression_ratio), 2)}})
        emit({"event": "done", "id": request["id"]})


def main() -> int:
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    add_cuda_libraries()
    worker = Worker()
    emit({"event": "ready", "pid": os.getpid()})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        request = {}
        try:
            request = json.loads(line)
            command = request.get("cmd")
            if command == "quit":
                break
            if command == "load":
                worker.load(request["model"], request.get("device") or "auto")
            elif command == "vad":
                worker.vad(request["wav"])
            elif command == "transcribe":
                worker.transcribe(request)
            else:
                emit({"event": "error", "message": f"unknown command {command!r}"})
        except Exception as exc:  # noqa: BLE001 - reported to the caller, the worker stays usable
            traceback.print_exc(file=sys.stderr)
            emit({"event": "error", "id": request.get("id"), "message": f"{type(exc).__name__}: {exc}"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
