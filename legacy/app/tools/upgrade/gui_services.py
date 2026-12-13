"""API and download settings shared by the desktop workbench and the full v2 panel."""
from __future__ import annotations

import json
import os
import tkinter as tk
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from tkinter import ttk
from urllib.parse import urlsplit

from upgrade import deepseek
from upgrade.config import ENGINE_SETTINGS_NAME, load_engine_settings, save_engine_settings
from upgrade.locks import ByteLock
from upgrade.storage import atomic_write_text, render_json


def read_settings(root: Path) -> dict:
    engine = load_engine_settings(root / ENGINE_SETTINGS_NAME)
    network = root / "settings/download-network.json"
    download = json.loads(network.read_text(encoding="utf-8")) if network.is_file() else (engine.get("download") or {})
    return {"ocr": (engine.get("ocr") or {}).get("provider", "magia"), "translation": (engine.get("translation") or {}).get("provider", "sakura"),
            "proxy": download.get("proxy") or ""}


def save_settings(root: Path, ocr: str, translate: str, proxy: str, key: str) -> None:
    if ocr not in {"magia", "deepseek"} or translate not in {"sakura", "deepseek"}:
        raise ValueError("请选择有效的 OCR 和翻译服务。")
    proxy = proxy.strip()
    if proxy:
        address = urlsplit(proxy)
        if (address.scheme not in {"http", "https", "socks5", "socks5h"} or not address.hostname or not address.port
                or address.username is not None or address.password is not None or address.path not in ("", "/") or address.query or address.fragment):
            raise ValueError("请填写代理协议、主机和端口，例如 http://127.0.0.1:7890。")
    with ByteLock(root / "settings/api-services.lock"):
        path = root / ENGINE_SETTINGS_NAME
        engine = load_engine_settings(path)
        if key.strip():
            deepseek.save_key(root, key)
        if "deepseek" in (ocr, translate):
            deepseek.require_key(root)
        engine["ocr"] = {**(engine.get("ocr") or {}), "provider": ocr}
        engine["translation"] = {**(engine.get("translation") or {}), "provider": translate}
        atomic_write_text(root / "settings/download-network.json", render_json({"proxy": proxy or None}))
        save_engine_settings(path, engine)


def open_settings(parent, root: Path, on_saved):
    settings = read_settings(root)
    win = tk.Toplevel(parent)
    win.title("API 与下载设置")
    win.transient(parent.winfo_toplevel())
    form = ttk.Frame(win, padding=15)
    form.pack(fill="both", expand=True)
    form.columnconfigure(1, weight=1)
    saved = deepseek.key_path(root).is_file() or bool(os.environ.get("DEEPSEEK_API_KEY"))
    key_label = "DeepSeek API Key（已配置）" if saved else "DeepSeek API Key"
    ttk.Label(form, text=key_label).grid(row=0, column=0, sticky="w", padx=(0, 12))
    entry = ttk.Entry(form, show="●", width=37)
    entry.grid(row=0, column=1, sticky="ew")
    ttk.Label(form, text="已保存的密钥可留空。密钥由当前 Windows 账户加密保存。").grid(row=1, columnspan=2, sticky="w", pady=(4, 10))
    selected = []
    for row, label, values, current in (
        (2, "画面文字识别", {"本机 MagiaTimeline": "magia", "DeepSeek OCR（发送抽取的画面）": "deepseek"}, settings['ocr']),
        (3, "日文字幕翻译", {"本机 Sakura": "sakura", "DeepSeek（发送字幕文本和相关术语）": "deepseek"}, settings['translation']),
    ):
        ttk.Label(form, text=label).grid(row=row, column=0, sticky="w", pady=4)
        combo = ttk.Combobox(form, values=list(values), state="readonly", width=37)
        combo.set(next(name for name, value in values.items() if value == current))
        combo.grid(row=row, column=1, sticky="ew", pady=4)
        selected.append((combo, values))
    ttk.Label(form, text="云端 OCR 每 0.5 秒取一帧，按成功识别的页数计费。日语听写在本机运行。").grid(row=4, columnspan=2, sticky="w", pady=5)
    ttk.Separator(form).grid(row=5, columnspan=2, sticky="ew", pady=7)
    ttk.Label(form, text="视频下载代理").grid(row=6, column=0, sticky="w")
    proxy = ttk.Entry(form)
    proxy.insert(0, settings['proxy'])
    proxy.grid(row=6, column=1, sticky="ew")
    ttk.Label(form, text="可留空使用系统网络，也可填写代理地址，例如 http://127.0.0.1:7890。").grid(row=7, columnspan=2, sticky="w", pady=4)
    feedback = tk.StringVar(value="")
    ttk.Label(form, textvariable=feedback, wraplength=460).grid(row=8, columnspan=2, sticky="w", pady=4)
    actions = ttk.Frame(form)
    actions.grid(row=9, columnspan=2, sticky="e")

    def verify():
        value = entry.get().strip()
        results = Queue()
        feedback.set("正在通过模型列表验证密钥…")
        check.configure(state="disabled")
        def test():
            try:
                return deepseek.test_key(value or deepseek.require_key(root))
            except (ValueError, OSError) as exc:
                return str(exc)
        def finished(message):
            if win.winfo_exists():
                feedback.set(message)
                check.configure(state="normal")
        Thread(target=lambda: results.put(test()), daemon=True).start()
        def poll():
            try:
                message = results.get_nowait()
            except Empty:
                win.after(100, poll)
            else:
                finished(message)
        win.after(100, poll)

    def save():
        ocr, translate = [mapping[combo.get()] for combo, mapping in selected]
        try:
            save_settings(root, ocr, translate, proxy.get(), entry.get())
        except (ValueError, OSError) as exc:
            feedback.set(str(exc))
            return
        entry.delete(0, "end")
        on_saved("已保存设置。新加入的任务使用所选 OCR 和翻译服务。")
        win.destroy()

    check = ttk.Button(actions, text="测试密钥", command=verify)
    check.pack(side="left", padx=4)
    ttk.Button(actions, text="保存设置", command=save).pack(side="left", padx=4)
    win.bind("<Escape>", lambda _: win.destroy())
    entry.focus_set()
    return win
