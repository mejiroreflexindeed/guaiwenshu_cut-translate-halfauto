"""User settings, the API key vault and finding tools/models on this computer.

The interface never asks the user to know a folder layout: tools and models are found by scanning, and every path
can also be picked with a file dialog. The API key is stored encrypted for the current Windows account (DPAPI)
and is never sent back to the interface.
"""

from __future__ import annotations

import copy
import ctypes
import json
import os
import shutil
import string
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import paths

DEFAULT_REQUIREMENTS = (
    "尽量贴原文直译，不擅自润色成另一种意思；保持原句的语气和节奏（疑问仍是疑问，吐槽仍是吐槽，未完句按未完句翻）。\n"
    "完整保留原文信息，不概括、不删减，人名和称呼不得省略；重复句保持重复。\n"
    "普通日语口语要翻译语义，不得按假名机械音译；确实无法确认的专有名词才音译。"
)

DEFAULTS: dict = {
    "projects_root": "",
    "tools": {"ffmpeg": "", "ffprobe": "", "llama_server": ""},
    "asr": {"model": "", "device": "auto", "language": "ja", "prompt": ""},
    "translate": {
        "engine": "local",              # "local": this program runs llama-server with a Sakura GGUF; "api": OpenAI-compatible service
        "target": "简体中文",
        "local": {"model": "", "gpu_layers": 999, "endpoint": ""},
        "api": {"base_url": "https://api.deepseek.com", "model": "deepseek-chat", "temperature": 0.3},
        "requirements": DEFAULT_REQUIREMENTS,
        "ai_review": True,
    },
    "network": {"proxy": ""},
    "export": {"encoder": "auto"},
    "scan_roots": [],
}

_lock = threading.RLock()


def _merge(base: dict, extra: dict) -> dict:
    result = copy.deepcopy(base)
    for key, value in (extra or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = value
    return result


def settings_path() -> Path:
    return paths.app_data() / "settings.json"


def load() -> dict:
    with _lock:
        try:
            stored = json.loads(settings_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            stored = {}
        settings = _merge(DEFAULTS, stored)
        if not settings["projects_root"]:
            settings["projects_root"] = str(paths.default_projects_root())
        return settings


def save(settings: dict) -> dict:
    with _lock:
        merged = _merge(DEFAULTS, settings)
        temporary = settings_path().with_suffix(".tmp")
        temporary.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, settings_path())
        return merged


def update(patch: dict) -> dict:
    with _lock:
        return save(_merge(load(), patch))


# --------------------------------------------------------------------------- the API key (DPAPI)

class _Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi(value: bytes, *, encrypt: bool) -> bytes:
    crypt, kernel = ctypes.WinDLL("crypt32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    function = crypt.CryptProtectData if encrypt else crypt.CryptUnprotectData
    function.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(_Blob)]
    function.restype = ctypes.c_int
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    buffer = (ctypes.c_ubyte * len(value)).from_buffer_copy(value)
    source, target = _Blob(len(value), buffer), _Blob()
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise OSError("Windows 无法为当前账户保护或读取密钥")
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel.LocalFree(target.data)


def _secret_path() -> Path:
    return paths.app_data() / "api-key.dat"


def set_api_key(key: str) -> None:
    key = key.strip()
    if not key:
        _secret_path().unlink(missing_ok=True)
        return
    if not key.isascii() or any(not 33 <= ord(ch) <= 126 for ch in key):
        raise ValueError("密钥里有不可见字符或空格，请重新复制完整的密钥。")
    data = key.encode("ascii")
    _secret_path().write_bytes(_dpapi(data, encrypt=True) if sys.platform == "win32" else data)


def api_key() -> str:
    path = _secret_path()
    if path.is_file():
        try:
            data = path.read_bytes()
            return (_dpapi(data, encrypt=False) if sys.platform == "win32" else data).decode("ascii")
        except (OSError, ValueError):
            return ""
    return os.environ.get("ROAST_STUDIO_API_KEY", "")


# --------------------------------------------------------------------------- finding tools and models

SKIP_DIRS = {"windows", "$recycle.bin", "system volume information", "node_modules", ".git", "__pycache__", "programdata", "appdata",
             "site-packages", ".venv", "venv"}
EXE = ".exe" if sys.platform == "win32" else ""


def is_whisper_model_dir(path: Path) -> bool:
    return (path / "model.bin").is_file() and (path / "config.json").is_file() and (
        (path / "vocabulary.json").is_file() or (path / "vocabulary.txt").is_file() or (path / "tokenizer.json").is_file())


def scan(root: Path, *, max_depth: int = 6, budget_seconds: float = 20.0) -> dict[str, list[str]]:
    """Look under `root` for the tools and models this program can use. Bounded in depth and time."""
    found: dict[str, list[str]] = {"ffmpeg": [], "ffprobe": [], "llama_server": [], "gguf": [], "whisper": []}
    deadline = time.monotonic() + budget_seconds
    stack = [(Path(root), 0)]
    while stack and time.monotonic() < deadline:
        folder, depth = stack.pop()
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        names = {entry.name.lower() for entry in entries}
        if "model.bin" in names and is_whisper_model_dir(folder):
            found["whisper"].append(str(folder))
        for entry in entries:
            lower = entry.name.lower()
            try:
                if entry.is_dir(follow_symlinks=False):
                    if depth < max_depth and lower not in SKIP_DIRS and not lower.startswith("."):
                        stack.append((Path(entry.path), depth + 1))
                elif lower == "ffmpeg" + EXE:
                    found["ffmpeg"].append(entry.path)
                elif lower == "ffprobe" + EXE:
                    found["ffprobe"].append(entry.path)
                elif lower in ("llama-server" + EXE, "server" + EXE) and ("llama" in str(folder).lower() or "llama.dll" in names or "ggml.dll" in names or "llama-server" in lower):
                    found["llama_server"].append(entry.path)
                elif lower.endswith(".gguf"):
                    found["gguf"].append(entry.path)
            except OSError:
                continue
    for key in found:
        found[key] = sorted(set(found[key]))
    return found


def default_scan_roots() -> list[Path]:
    roots = [paths.bundled_bin(), paths.REPO_DIR / "models"]
    if sys.platform == "win32":
        for letter in string.ascii_uppercase:
            drive = Path(f"{letter}:\\")
            if drive.exists():
                roots += [drive / name for name in ("AI", "ai", "Models", "models", "Tools", "tools", "ffmpeg")]
    return [root for root in roots if root.is_dir()]


def _ffmpeg_rank(path: str) -> tuple:
    """Prefer an FFmpeg that can draw subtitles (libass), then the newest build."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        version = subprocess.run([path, "-hide_banner", "-version"], capture_output=True, text=True, timeout=10, creationflags=flags).stdout
        filters = subprocess.run([path, "-hide_banner", "-filters"], capture_output=True, text=True, timeout=10, creationflags=flags).stdout
    except (OSError, subprocess.SubprocessError):
        return (-1, "", 0)
    import re
    stamp = re.search(r"ffmpeg version (\d{4}-\d{2}-\d{2}|n?\d+(?:\.\d+)*)", version)
    text = stamp.group(1).lstrip("n") if stamp else ""
    dated = text if "-" in text else ""               # nightly builds carry a date; releases a number (7.1 is from late 2024)
    number = tuple(int(part) for part in text.split(".")) if text and "-" not in text else ()
    year = dated[:4] if dated else str(2017 + number[0]) if number else "0"
    return (1 if " subtitles " in filters else 0, year, len(version))


def _version_rank(path: str) -> tuple:
    """Prefer newer llama servers and larger whisper models when several are found."""
    lower = path.lower()
    order = ["large-v3", "large-v2", "large", "medium", "small", "base", "tiny"]
    return (next((i for i, name in enumerate(order) if name in lower), len(order)), len(path))


def autodetect(settings: dict | None = None, extra_roots: list[str] | None = None) -> dict:
    """Fill in every tool/model that is not set yet. Returns the updated settings and what was found."""
    settings = settings or load()
    found: dict[str, list[str]] = {"ffmpeg": [], "ffprobe": [], "llama_server": [], "gguf": [], "whisper": []}
    for name in ("ffmpeg", "ffprobe"):
        on_path = shutil.which(name)
        if on_path:
            found[name].append(on_path)
    roots = default_scan_roots() + [Path(item) for item in (settings.get("scan_roots") or []) + (extra_roots or []) if Path(item).is_dir()]
    for root in roots:
        for key, values in scan(root).items():
            found[key] += [value for value in values if value not in found[key]]
    tools = settings["tools"]
    for name in ("ffmpeg", "ffprobe", "llama_server"):
        if not (tools.get(name) and Path(tools[name]).is_file()) and found[name]:
            if name == "ffmpeg":
                tools[name] = max(found[name], key=_ffmpeg_rank)
            else:
                tools[name] = sorted(found[name], key=lambda p: ("llama-server" not in p.lower(), len(p)))[0]
    if not _model_ready(settings["asr"].get("model", "")) and found["whisper"]:
        settings["asr"]["model"] = sorted(found["whisper"], key=_version_rank)[0]
    local = settings["translate"]["local"]
    if not (local.get("model") and Path(local["model"]).is_file()) and found["gguf"]:
        sakura = [path for path in found["gguf"] if "sakura" in path.lower() or "galtransl" in path.lower()]
        if sakura:
            local["model"] = sorted(sakura, key=len)[0]
    if extra_roots:
        settings["scan_roots"] = sorted(set((settings.get("scan_roots") or []) + extra_roots))
    return {"settings": save(settings), "found": found}


def _model_ready(model: str) -> bool:
    return bool(model) and (is_whisper_model_dir(Path(model)) or (not any(sep in model for sep in "/\\") and len(model) < 40))


def tool(settings: dict, name: str) -> str:
    """Resolved executable path for ffmpeg / ffprobe / llama_server, or '' when missing."""
    configured = settings["tools"].get(name) or ""
    if configured and Path(configured).is_file():
        return configured
    bundled = paths.bundled_bin() / ((name.replace("_", "-")) + EXE)
    if bundled.is_file():
        return str(bundled)
    return shutil.which(name.replace("_", "-")) or ""


def gpu_info() -> dict | None:
    try:
        done = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader,nounits"],
                              capture_output=True, text=True, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        name, total, free = [part.strip() for part in done.stdout.strip().splitlines()[0].split(",")]
        return {"name": name, "total_mb": int(total), "free_mb": int(free)}
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def environment(settings: dict | None = None) -> list[dict]:
    """What a first-time user needs before the one-click workflow can run, in plain words."""
    settings = settings or load()
    translate = settings["translate"]
    items = [
        {"key": "ffmpeg", "label": "视频处理（FFmpeg）", "ok": bool(tool(settings, "ffmpeg")) and bool(tool(settings, "ffprobe")),
         "detail": tool(settings, "ffmpeg") or "没有找到 ffmpeg 和 ffprobe"},
        {"key": "asr", "label": "语音识别模型", "ok": _model_ready(settings["asr"]["model"]), "detail": settings["asr"]["model"] or "没有找到 Whisper 模型"},
    ]
    if translate["engine"] == "local":
        local = translate["local"]
        ready = bool(local.get("endpoint")) or (bool(tool(settings, "llama_server")) and bool(local.get("model")) and Path(local["model"]).is_file())
        items.append({"key": "translate", "label": "翻译（本机模型）", "ok": ready,
                      "detail": (Path(local["model"]).name if local.get("model") else "没有找到翻译模型") if not local.get("endpoint") else local["endpoint"]})
    else:
        items.append({"key": "translate", "label": "翻译（在线接口）", "ok": bool(api_key()),
                      "detail": f"{translate['api']['base_url']} · {translate['api']['model']}" if api_key() else "还没有填写 API 密钥"})
    return items


def public(settings: dict | None = None) -> dict:
    """Settings as the interface may see them: no secrets, plus resolved tools and readiness."""
    settings = settings or load()
    return {**settings, "has_api_key": bool(api_key()), "environment": environment(settings), "gpu": gpu_info(),
            "resolved_tools": {name: tool(settings, name) for name in ("ffmpeg", "ffprobe", "llama_server")}}
