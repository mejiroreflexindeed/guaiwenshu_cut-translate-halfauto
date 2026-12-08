"""Windows desktop entry for video submission, bilingual review and FFmpeg export."""
from __future__ import annotations

import argparse
import sys
from functools import partial
from pathlib import Path
from tkinter import messagebox

from dictionary_editor import load_glossary_dictionary, update_dictionary_row, write_glossary_dictionary
from quick_workbench import Workbench
from upgrade.config import APP_CONFIG_NAME, ENGINE_SETTINGS_NAME, default_data_root, load_app_config, load_engine_settings, save_engine_settings
from upgrade.contracts import ContractError
from upgrade.dictionary import resolve_inputs
from upgrade.gui import run_cli
from upgrade.locks import ByteLock
from upgrade.source import TIMING_REVIEW_MS
from upgrade.storage import atomic_write_bytes
from workbench_ui import DesktopWorkbench


STAGES = {
    "INPUT": "正在下载视频",
    "MEDIA_PREP": "正在准备视频和音频",
    "OCR": "正在识别画面文字",
    "ASR": "正在识别日语语音",
    "SOURCE": "正在整理日文字幕",
    "TRANSLATION": "正在翻译中文字幕",
    "SUBTITLE_BUILD": "正在生成字幕文件",
    "QUALITY_AND_COMMIT": "正在检查字幕",
}
ERROR_MESSAGES = {
    "FONT_MISSING": "缺少字幕字体或字形。检查 Windows 的字体后可从原项目重新导出。",
    "SUBTITLE_INVALID": "字幕未通过检查。可在完整版查看任务和已保存的识别结果。",
    "NEEDS_SELECTION": "这段视频需要指定音轨或视频轨。可在完整版的任务队列中处理。",
    "DICTIONARY_UNSUPPORTED": "当前词典有需要确认的条目。可在完整版的任务队列中查看。",
    "RESOURCE_MISSING": "软件找不到所需工具或模型。请检查本机资源路径。",
    "RESOURCE_CHANGED": "工具或模型与登记的版本不同。请先核对资源配置。",
    "SERVER_PORT_CONFLICT": "本机翻译服务被占用。服务空闲后可点「继续」。",
    "EXECUTOR_BUSY": "后台已有任务正在处理，结束后可以继续当前操作。",
    "CONTEXT_EXCEEDED": "本机模型无法一次处理这段文字。可在「详情」查看具体位置。",
}


def describe_error(error, stage=None):
    error = error or {}
    code, details = error.get("code"), error.get("details") or {}
    kind = details.get("kind") or error.get("kind")
    if kind == "download_forbidden":
        return "视频站拒绝了下载。可以重试，或选择已下载的本地视频。"
    if kind == "deepseek_credential":
        return "请在主窗口右上角的「API 设置」填写 DeepSeek API Key。"
    if code in {"RESOURCE_MISSING", "RESOURCE_CHANGED"} and details.get("failures"):
        names = "、".join(item["resource_id"] for item in details["failures"])
        return f"请在「工具 → 本机工具与模型」检查 {names}。"
    if kind == "download_network":
        return "下载网络连接失败。请在「API 设置」检查视频下载代理，然后点「继续」。"
    if kind == "no_audio_stream":
        return "视频没有音轨。可在「工具 → 高级 → 识别方式」选「只识别画面」，再加入这段视频。"
    if kind == "unclean_shutdown":
        return "后台制作进程已退出。点「继续」可从已保存的进度接着处理。"
    if stage == "INPUT" and "yt-dlp" in (error.get("message") or ""):
        return "下载失败。请确认链接能打开，并检查网络连接。"
    if kind == "translation_review":
        return "有译文需要校对。请先修订字幕，再压制成片。"
    if code == "SUBTITLE_INVALID" and kind == "bounds":
        overrun = max((cue["end_ms"] - cue["media_duration_ms"] for cue in details.get("cues", [])), default=0)
        message = f"字幕超出视频末尾 {overrun / 1000:.2f} 秒。" if overrun >= TIMING_REVIEW_MS else "有字幕落在视频的可显示范围之外。"
        return message + "识别结果已保存，可从「工具 → 高级」打开完整版查看。"
    return ERROR_MESSAGES.get(code, error.get("message") or "任务已暂停或停止。可在完整版查看原任务。")


def editable_glossary_path(root: Path) -> Path:
    settings_path = root / ENGINE_SETTINGS_NAME
    with ByteLock(root / "settings" / "glossary.lock"):
        settings = load_engine_settings(settings_path)
        dictionary_settings = settings.get("dictionary", {})
        if not isinstance(dictionary_settings, dict):
            raise ValueError("词典配置格式错误。")
        glossary = resolve_inputs(settings)["glossary"]
        if glossary and glossary["origin"] == "user_file":
            return glossary["path"]
        local = settings_path.with_name("translation_glossary.json")
        if not local.exists():
            original = glossary["path"].read_bytes() if glossary else b"{}\n"
            atomic_write_bytes(local, original)
        load_glossary_dictionary(local)
        settings["dictionary"] = {**dictionary_settings, "glossary": str(local)}
        save_engine_settings(settings_path, settings)
        return local


def save_glossary_entry(root: Path, path: Path, source: str, target: str) -> None:
    with ByteLock(root / "settings" / "glossary.lock"):
        if not path.is_file():
            raise FileNotFoundError(f"找不到词典文件：{path}")
        rows = load_glossary_dictionary(path)
        for index, row in enumerate(rows):
            if row["source"] == source:
                update_dictionary_row(rows, index, source=source, target=target)
                break
        else:
            rows.append({"source": source, "target": target})
        write_glossary_dictionary(path, rows)


def prepare_root(root: Path) -> bool:
    config = root / APP_CONFIG_NAME
    first_run = False
    if not config.is_file():
        with ByteLock(root / "locks/workbench-init.lock"):
            if not config.is_file():
                code, result = run_cli("config", "init", "--data-root", str(root))
                if code or not result.get("ok"):
                    raise ValueError((result.get("error") or {}).get("message") or "无法建立任务数据目录。")
                first_run = True
    if Path(load_app_config(config)["data_root"]).resolve() != root:
        raise ValueError("这个目录的 app.json 指向其他数据目录，请选择原来的任务目录。")
    (root / "exports").mkdir(exist_ok=True)
    return first_run


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="自动烤肉机桌面工作台")
    parser.add_argument("--data-root", type=Path, default=Path(default_data_root()), help="保存任务、词典和设置的目录")
    parser.add_argument("--workbench-worker", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    script = Path(__file__).resolve()
    if args.workbench_worker:
        Workbench(args.workbench_worker.resolve(), script).run_worker()
        return 0
    root = args.data_root.expanduser().resolve()
    try:
        first_run = prepare_root(root)
    except (OSError, ValueError) as exc:
        messagebox.showerror("打开任务目录失败", str(exc))
        return 1
    assets = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else script.parents[1]
    window = DesktopWorkbench(root, script, assets / "assets/quick_roast.ico", partial(editable_glossary_path, root),
                              partial(save_glossary_entry, root), describe_error, STAGES)
    if first_run:
        window.status.set("首次使用请到「工具 → 本机工具与模型」选择文件。")
    window.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
