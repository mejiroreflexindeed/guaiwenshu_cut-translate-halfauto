"""DeepSeek desktop credentials and the official OCR and model-list endpoints."""
from __future__ import annotations

import ctypes
import http.client
import json
import os
import socket
import threading
import uuid
from ctypes import wintypes
from pathlib import Path

from upgrade.contracts import ContractError
from upgrade.process_runner import CancelToken
from upgrade.storage import atomic_write_bytes

HOST = "api.deepseek.com"
ENDPOINT = "https://" + HOST
MODEL = "deepseek-flash"


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def _protect(value: bytes, *, encrypt: bool) -> bytes:
    if os.name != "nt":
        raise ValueError("此系统可通过 DEEPSEEK_API_KEY 提供密钥。")
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    function = crypt.CryptProtectData if encrypt else crypt.CryptUnprotectData
    function.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    function.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    buffer = (ctypes.c_ubyte * len(value)).from_buffer_copy(value)
    source, target = _Blob(len(value), buffer), _Blob()
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise ValueError("Windows 无法使用当前账户保护或读取密钥，请在 API 设置中重新填写。")
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel.LocalFree(target.data)


def key_path(root: Path) -> Path:
    return Path(root) / "settings/deepseek.dpapi"


def clean_key(key: str) -> str:
    key = key.strip()
    if not key or not key.isascii() or any(not 33 <= ord(ch) <= 126 for ch in key):
        raise ValueError("请填写完整的 DeepSeek API Key。")
    return key


def save_key(root: Path, key: str) -> None:
    atomic_write_bytes(key_path(root), _protect(clean_key(key).encode("ascii"), encrypt=True))


def require_key(root: Path) -> str:
    path = key_path(root)
    if path.is_file():
        return clean_key(_protect(path.read_bytes(), encrypt=False).decode("ascii"))
    value = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if value:
        return clean_key(value)
    raise ContractError("RESOURCE_MISSING", "请在主窗口的「API 设置」填写 DeepSeek API Key。",
                        details={"kind": "deepseek_credential"})


def http_error(status: int) -> ContractError:
    reasons = {400: "请求格式被拒绝", 401: "密钥无效，请在「API 设置」重新填写", 402: "账户余额不足", 403: "账户没有此接口的权限",
               408: "上传超时，请检查网络后继续", 413: "图片批次太大", 429: "请求过于频繁",
               503: "服务繁忙，请稍后继续", 504: "上传或提交识别超时"}
    return ContractError("PROCESS_FAILED", f"DeepSeek HTTP {status}，{reasons.get(status, '服务暂时无法完成请求')}。",
                         retryable=status in (408, 429) or status >= 500, details={"kind": "deepseek_http", "http_status": status})


def _api(method: str, path: str, key: str, *, body: bytes | None = None, content_type: str | None = None, cancel: CancelToken | None = None) -> dict:
    headers = {"Authorization": "Bearer " + clean_key(key), "Accept": "application/json"}
    if content_type:
        headers["Content-Type"] = content_type
    conn = http.client.HTTPSConnection(HOST, timeout=15)
    finished = threading.Event()
    try:
        if cancel and cancel.is_set():
            raise ContractError("PROCESS_CANCELLED", "画面识别已停止。", retryable=True)
        conn.connect()
        sock = conn.sock
        if body and sock:
            sock.settimeout(190)
        if cancel and sock:
            def watch():
                while not finished.wait(0.25):
                    if cancel.is_set():
                        try:
                            sock.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
                        return
            threading.Thread(target=watch, daemon=True).start()
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        if response.status != 200:
            raise http_error(response.status)
        raw = response.read()
        if cancel and cancel.is_set():
            raise ContractError("PROCESS_CANCELLED", "画面识别已停止。", retryable=True)
        try:
            result = json.loads(raw)
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise ContractError("PROCESS_FAILED", "DeepSeek 返回的数据不是有效 JSON。") from exc
        if not isinstance(result, dict):
            raise ContractError("PROCESS_FAILED", "DeepSeek 返回了无效的 JSON 对象。")
        if "error" in result:
            error = result["error"] if isinstance(result["error"], dict) else {}
            if path == "/v1/tools/ocr" and ("gateway_timeout_error" in (error.get("code"), error.get("type")) or
                                           error.get("message") in ("OCR did not finish in time", "OCR did not finish within 180 seconds")):
                raise ContractError("PROCESS_FAILED", "DeepSeek OCR 识别超时。", retryable=True, details={"kind": "deepseek_ocr_timeout"})
            busy = error.get("message") in ("The OCR service is temporarily unavailable. Please try again later.", "Internal Server Error")
            reason = "服务暂时繁忙，请稍后继续。" if busy else "服务返回了处理错误，请检查任务日志后继续。"
            raise ContractError("PROCESS_FAILED", "DeepSeek " + reason, retryable=busy, details={"kind": "deepseek_api_error"})
        return result
    except (OSError, http.client.HTTPException) as exc:
        if cancel and cancel.is_set():
            raise ContractError("PROCESS_CANCELLED", "画面识别已停止，已识别的画面可以继续使用。", retryable=True) from exc
        raise ContractError("PROCESS_FAILED", "连接 DeepSeek 失败，请检查网络后重试。", retryable=True,
                            details={"kind": "deepseek_network"}) from exc
    finally:
        finished.set()
        conn.close()


def test_key(key: str) -> str:
    result = _api("GET", "/models", key)
    models = result.get("data")
    if not isinstance(models, list) or not all(isinstance(item, dict) and isinstance(item.get("id"), str) for item in models):
        raise ValueError("DeepSeek 模型列表格式异常。")
    available = {item["id"] for item in models}
    return "密钥验证成功。可用翻译模型 " + MODEL if MODEL in available else "密钥验证成功，但账户的模型列表里没有 " + MODEL


def ocr_pages(file_bytes: bytes, count: int, key: str, *, cancel: CancelToken | None = None) -> tuple[str, list[str]]:
    boundary = uuid.uuid4().hex
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="purpose"\r\n\r\ntext_recognition\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="frames.pdf"\r\n'
            'Content-Type: application/pdf\r\n\r\n').encode() + file_bytes + f"\r\n--{boundary}--\r\n".encode()
    result = _api("POST", "/v1/tools/ocr", key, body=body, content_type=f"multipart/form-data; boundary={boundary}", cancel=cancel)
    pages = result.get("pages")
    if result.get("object") != "ocr.result" or result.get("purpose") != "text_recognition" or not isinstance(result.get("id"), str) or (
        result.get("page_count") != count or not isinstance(pages, list) or len(pages) != count
    ):
        raise ContractError("PROCESS_FAILED", "DeepSeek OCR 返回的页数或格式与送出的画面不符。")
    ordered = {}
    for page in pages:
        if not isinstance(page, dict) or type(page.get("index")) is not int or not isinstance(page.get("text"), str) or page.get("finish_reason") != "stop":
            raise ContractError("PROCESS_FAILED", "DeepSeek OCR 返回了截断或格式异常的画面文字。")
        ordered[page["index"]] = page["text"]
    if set(ordered) != set(range(count)):
        raise ContractError("PROCESS_FAILED", "DeepSeek OCR 的页码无法对应到视频画面。")
    return result["id"], [ordered[i] for i in range(count)]
