"""Language models: the local llama-server this program starts for a Sakura GGUF, and OpenAI-compatible services.

Both are reached over HTTP, so swapping the model or the provider is a setting, not a code change.
"""

from __future__ import annotations

import asyncio
import re
import socket
import subprocess
import threading
import time
from pathlib import Path

import httpx

from . import paths, procs, settings as settings_module
from .media import HIDDEN, Cancelled

SAKURA_SYSTEM_09 = "你是一个轻小说翻译模型，可以流畅通顺地以日本轻小说的风格将日文翻译成简体中文，并联系上下文正确使用人称代词，不擅自添加原文中没有的代词。"
SAKURA_SYSTEM_10 = ("你是一个轻小说翻译模型，可以流畅通顺地使用给定的术语表以日本轻小说的风格将日文翻译成简体中文，并联系上下文正确使用人称代词，"
                    "注意不要混淆使役态和被动态的主语和宾语，不要擅自添加原文中没有的代词，也不要擅自增加或减少换行。")


class LlmError(Exception):
    """A problem the user can act on; the message is shown as it is."""


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


VRAM_HEADROOM_MB = 1500             # left free on the card for the desktop, the player and other programs
CONTEXT_TOKENS = 2048               # one request at a time: a batch of lines with its context needs well under this


def gguf_shape(model: Path) -> tuple[int, int]:
    """(layers, embedding width) from the GGUF header; (32, 4096) when it cannot be read."""
    import struct
    sizes = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
    found: dict[str, int] = {}
    try:
        with open(model, "rb") as handle:
            def number(fmt: str) -> int:
                return struct.unpack("<" + fmt, handle.read(struct.calcsize(fmt)))[0]

            def text() -> str:
                return handle.read(number("Q")).decode("utf-8", "replace")

            def skip(kind: int) -> None:
                if kind == 8:
                    handle.seek(number("Q"), 1)
                elif kind == 9:
                    inner, count = number("I"), number("Q")
                    if inner in sizes:
                        handle.seek(sizes[inner] * count, 1)
                    else:
                        for _ in range(count):
                            skip(inner)
                else:
                    handle.seek(sizes[kind], 1)
            if handle.read(4) == b"GGUF":
                number("I")
                number("Q")
                for _ in range(min(number("Q"), 4000)):
                    key, kind = text(), number("I")
                    name = key.rsplit(".", 1)[-1]
                    if name in ("block_count", "embedding_length") and kind in (4, 5, 10, 11):
                        found[name] = int(number({4: "I", 5: "i", 10: "Q", 11: "q"}[kind]))
                        if len(found) == 2:
                            break
                    else:
                        skip(kind)
    except (OSError, struct.error, KeyError):
        pass
    return found.get("block_count", 32), found.get("embedding_length", 4096)


def layers_for(size_bytes: int, shape: tuple[int, int], free_mb: float, wanted: int) -> int:
    """Layers that fit in `free_mb` of graphics memory; `wanted` (the setting, "all" by default) when everything fits.

    What the server holds on the card, as measured with llama.cpp's Vulkan backend: the weights of the layers placed
    there (the file size spread over the layers), the context cache (2 × layers × context × width × 2 bytes — 1.6 GB
    for a 13B model at 2048 tokens) and about 2.4 GB the backend keeps for itself. Asking for more than is free does
    not fail: Windows quietly spills into ordinary memory and everything becomes many times slower, so the count is
    cut to what fits with room to spare for the desktop."""
    layers, width = shape
    per_layer_mb = size_bytes / 1048576 * 0.96 / (layers + 1)
    fixed_mb = 2 * layers * CONTEXT_TOKENS * width * 2 / 1048576 + 2400
    fit = int((free_mb - VRAM_HEADROOM_MB - fixed_mb) / per_layer_mb)
    return wanted if fit >= layers + 1 else max(0, fit)


class LocalServer:
    """One llama-server child process for the configured GGUF, started when first needed."""

    def __init__(self) -> None:
        self.process: subprocess.Popen | None = None
        self.signature: tuple | None = None
        self.url = ""
        self.lock = threading.Lock()
        self.last_used = 0.0
        self.log_path = paths.app_data() / "logs" / "llama-server.log"

    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def stop(self) -> None:
        process, self.process, self.signature = self.process, None, None
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()

    @staticmethod
    def layers_that_fit(model: Path, wanted: int) -> int:
        """How many layers to put on the graphics card, given the memory that is free right now."""
        gpu = settings_module.gpu_info()
        if gpu is None:
            return 0
        return layers_for(model.stat().st_size, gguf_shape(model), gpu["free_mb"], wanted)

    def ensure(self, executable: str, model: str, gpu_layers: int, cancel: threading.Event | None = None) -> str:
        with self.lock:
            signature = (executable, model)
            self.last_used = time.monotonic()
            if self.running() and self.signature == signature:
                return self.url
            self.stop()
            if not executable or not Path(executable).is_file():
                raise LlmError("没有找到 llama-server，请在设置里指定。")
            if not model or not Path(model).is_file():
                raise LlmError("没有找到翻译模型文件（.gguf），请在设置里指定。")
            port = _free_port()
            layers = self.layers_that_fit(Path(model), gpu_layers)
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            command = [executable, "-m", model, "-c", str(CONTEXT_TOKENS), "-ngl", str(layers), "--host", "127.0.0.1", "--port", str(port), "-np", "1", "--log-disable"]
            self.process = procs.adopt(subprocess.Popen(command, cwd=str(Path(executable).parent), stdout=open(self.log_path, "ab"), stderr=subprocess.STDOUT,
                                                        creationflags=HIDDEN))
            self.signature, self.url, self.layers = signature, f"http://127.0.0.1:{port}", layers
            deadline = time.monotonic() + 300
            while time.monotonic() < deadline:
                if cancel is not None and cancel.is_set():
                    self.stop()
                    raise Cancelled()
                if self.process.poll() is not None:
                    self.signature = None
                    raise LlmError(f"翻译模型没有启动成功（可能是显存或内存不够）。详细记录在 {self.log_path}")
                try:
                    reply = httpx.get(self.url + "/health", timeout=2, trust_env=False)
                    if reply.status_code == 200 and reply.json().get("status", "ok") in ("ok", "no slot available"):
                        return self.url
                    if reply.status_code == 404 and httpx.get(self.url + "/v1/models", timeout=2, trust_env=False).status_code == 200:
                        return self.url
                except (httpx.HTTPError, ValueError):
                    pass
                time.sleep(0.5)
            self.stop()
            raise LlmError("翻译模型加载超时。")


local_server = LocalServer()


def sakura_version(model: str) -> str:
    name = Path(model).name.lower()
    return "0.9" if re.search(r"v?0\.9", name) else "1.0"


def sakura_prompt(text: str, pairs: list[tuple[str, str, str]], version: str, history: tuple[str, str] | None = None) -> str:
    """ChatML prompt for a Sakura model. `history` is (earlier Japanese, its translation): the lines before this batch,
    shown to the model as an exchange it already had, so it keeps names and tone without translating them again."""
    if version == "0.9":
        system, lead = SAKURA_SYSTEM_09, "将下面的日文文本翻译成中文："
    else:
        table = "\n".join(f"{source}->{target}" + (f" #{note}" if note else "") for source, target, note in pairs)
        system, lead = SAKURA_SYSTEM_10, f"根据以下术语表（可以为空）：\n{table}\n\n将下面的日文文本根据上述术语表的对应关系和备注翻译成中文："
    turns = f"<|im_start|>system\n{system}<|im_end|>\n"
    if history and history[0].strip() and history[1].strip():
        turns += f"<|im_start|>user\n{lead}{history[0]}<|im_end|>\n<|im_start|>assistant\n{history[1]}<|im_end|>\n"
    return turns + f"<|im_start|>user\n{lead}{text}<|im_end|>\n<|im_start|>assistant\n"


async def sakura_complete(client: httpx.AsyncClient, base_url: str, prompt: str, *, source_chars: int, frequency_penalty: float = 0.0,
                          temperature: float = 0.1) -> str:
    payload = {"prompt": prompt, "n_predict": min(1024, source_chars * 3 + 64), "temperature": temperature, "top_p": 0.3 if temperature <= 0.2 else 0.8, "top_k": 40, "repeat_penalty": 1.0,
               "frequency_penalty": frequency_penalty, "stop": ["<|im_end|>"], "cache_prompt": False}
    try:
        reply = await client.post(base_url.rstrip("/") + "/completion", json=payload, timeout=180)
        reply.raise_for_status()
        return str(reply.json().get("content", "")).strip()
    except httpx.HTTPError as exc:
        raise LlmError(f"本机翻译模型没有回应：{exc}") from exc


def chat_url(base_url: str) -> str:
    base = base_url.strip().rstrip("/")
    return base + ("/chat/completions" if re.search(r"/v\d+$", base) else "/v1/chat/completions")


HTTP_REASONS = {400: "请求格式被服务拒绝", 401: "API 密钥无效，请在设置里重新填写", 402: "账户余额不足", 403: "这个密钥没有使用该模型的权限",
                404: "接口地址或模型名称不对", 429: "请求太频繁，稍后会自动重试"}


async def chat(client: httpx.AsyncClient, api: dict, key: str, messages: list[dict], *, json_mode: bool = False, max_tokens: int = 4096) -> str:
    """One chat completion against an OpenAI-compatible service, with patience for rate limits and brief outages."""
    if not key and "127.0.0.1" not in api["base_url"] and "localhost" not in api["base_url"]:
        raise LlmError("还没有填写 API 密钥，请在设置里填写。")
    payload = {"model": api["model"], "messages": messages, "temperature": float(api.get("temperature", 0.3)), "max_tokens": max_tokens, "stream": False}
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    problem = ""
    for attempt in range(4):
        try:
            reply = await client.post(chat_url(api["base_url"]), json=payload, headers=headers, timeout=180)
        except httpx.HTTPError as exc:
            problem = f"连接不上翻译服务（{type(exc).__name__}）"
            await asyncio.sleep(2 * (attempt + 1))
            continue
        if reply.status_code == 200:
            try:
                return str(reply.json()["choices"][0]["message"]["content"] or "").strip()
            except (KeyError, IndexError, ValueError) as exc:
                raise LlmError("翻译服务返回了无法理解的内容。") from exc
        problem = HTTP_REASONS.get(reply.status_code, f"翻译服务返回错误 {reply.status_code}")
        if reply.status_code == 400 and json_mode and attempt == 0:      # a service without JSON mode: ask in plain text
            payload.pop("response_format", None)
            continue
        if reply.status_code not in (429, 500, 502, 503, 504):
            raise LlmError(problem + "。")
        await asyncio.sleep(3 * (attempt + 1))
    raise LlmError(problem + "，重试几次仍未成功。")


def http_client(proxy: str = "") -> httpx.AsyncClient:
    return httpx.AsyncClient(proxy=proxy or None, trust_env=False)    # only the proxy the user set; never one picked up from the environment
