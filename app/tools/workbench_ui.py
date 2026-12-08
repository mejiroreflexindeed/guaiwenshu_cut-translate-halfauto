"""Windows desktop workbench: entry, task queue, and subtitle proofreading."""
from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import tkinter as tk
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from tkinter import filedialog, messagebox, simpledialog, ttk

from dictionary_editor import load_glossary_dictionary, write_glossary_dictionary
from quick_workbench import VIDEO_KINDS, Workbench
from upgrade import gui_services
from upgrade.contracts import ContractError
from upgrade.gui_queue import format_elapsed
from upgrade.locks import ByteLock
from upgrade.runner import load_envelope, project_dir
from upgrade.subtitles import srt_time


STATUS = {"QUEUED": "等待制作", "RUNNING": "制作中", "FAILED": "失败", "INTERRUPTED": "已停止，可继续",
          "CANCELLED": "已取消", "COMPLETED": "已完成"}


class GlossaryTable(simpledialog.Dialog):
    def __init__(self, parent, path, lock):
        self.path, self.lock = path, lock
        self.loaded = path.read_bytes()
        self.words = {item["source"]: item for item in load_glossary_dictionary(path)}
        super().__init__(parent, "翻译词典")

    def body(self, parent):
        parent.columnconfigure(1, weight=1)
        self.find, self.source, self.target = (tk.StringVar(self) for _ in range(3))
        ttk.Label(parent, text="搜索").grid(row=0, column=0, sticky="w", padx=5)
        search = ttk.Entry(parent, textvariable=self.find)
        search.grid(row=0, column=1, columnspan=2, sticky="ew", pady=5)
        self.table = ttk.Treeview(parent, columns=("ja", "zh"), show="headings", height=10, selectmode="browse")
        for key, text in (("ja", "日文原词"), ("zh", "中文译名")):
            self.table.heading(key, text=text)
            self.table.column(key, width=215)
        self.table.grid(row=1, column=0, columnspan=3, sticky="nsew")
        scroll = ttk.Scrollbar(parent, orient="vertical", command=self.table.yview)
        scroll.grid(row=1, column=3, sticky="ns")
        self.table.configure(yscrollcommand=scroll.set)
        self.table.bind("<<TreeviewSelect>>", self.pick)
        self.find.trace_add("write", lambda *_: self.draw())
        for row, label, var in ((2, "日文原词", self.source), (3, "中文译名", self.target)):
            ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=5)
            ttk.Entry(parent, textvariable=var).grid(row=row, column=1, columnspan=2, sticky="ew", pady=4)
        actions = ttk.Frame(parent)
        actions.grid(row=4, column=0, columnspan=3, sticky="w")
        ttk.Button(actions, text="添加或更新", command=self.put).pack(side="left", padx=3)
        ttk.Button(actions, text="删除选中", command=self.remove).pack(side="left", padx=3)
        ttk.Button(actions, text="粘贴两列", command=self.paste).pack(side="left", padx=3)
        self.draw()
        return search

    def draw(self):
        self.table.delete(*self.table.get_children())
        term = self.find.get().casefold()
        for source, item in sorted(self.words.items()):
            if term in f"{source} {item['target']}".casefold():
                self.table.insert("", "end", iid=source, values=(source, item["target"]))

    def pick(self, _event):
        if self.table.selection():
            source = self.table.selection()[0]
            self.source.set(source)
            self.target.set(self.words[source]["target"])

    def _set_word(self, source, target):
        self.words[source] = {**self.words.get(source, {}), "source": source, "target": target}

    def put(self):
        source, target = self.source.get().strip(), self.target.get().strip()
        if source and target:
            self._set_word(source, target)
            self.draw()
        else:
            messagebox.showwarning("翻译词典", "请填写日文原词和中文译名。", parent=self)

    def remove(self):
        if self.table.selection():
            del self.words[self.table.selection()[0]]
            self.source.set("")
            self.target.set("")
            self.draw()

    def paste(self):
        try:
            pairs = [line.split("\t") for line in self.clipboard_get().splitlines() if line.strip()]
        except tk.TclError:
            pairs = []
        if not pairs or any(len(row) != 2 or not all(value.strip() for value in row) for row in pairs):
            messagebox.showwarning("翻译词典", "请先复制两列文本。每行是日文原词和中文译名，中间用 Tab 分隔。", parent=self)
            return
        for source, target in pairs:
            self._set_word(source.strip(), target.strip())
        self.draw()

    def buttonbox(self):
        frame = ttk.Frame(self)
        frame.pack(pady=(6, 12))
        ttk.Button(frame, text="保存词典", command=self.ok).pack(side="left", padx=4)
        ttk.Button(frame, text="取消", command=self.cancel).pack(side="left", padx=4)
        self.bind("<Escape>", self.cancel)

    def validate(self):
        try:
            source, target = self.source.get().strip(), self.target.get().strip()
            if bool(source) != bool(target):
                raise ValueError("请补全正在编辑的词条。")
            if source:
                self._set_word(source, target)
            with ByteLock(self.lock):
                if self.path.read_bytes() != self.loaded:
                    raise ValueError("词典已在别处更新。请重新打开后合并。")
                write_glossary_dictionary(self.path, list(self.words.values()))
        except (ValueError, OSError) as exc:
            messagebox.showerror("翻译词典", str(exc), parent=self)
            return False
        return True

    def apply(self):
        self.result = True


class DesktopWorkbench(tk.Tk):
    def __init__(self, root, script, icon, glossary_path, add_word, error_message, stages):
        super().__init__()
        self.root_path = Path(root)
        self.workbench = Workbench(self.root_path, script)
        self.glossary_path = glossary_path
        self.add_word = add_word
        self.error_message = error_message
        self.stages = stages
        self.replies, self.rows = Queue(), {}
        self.polling = self.working = self.closing = False
        self.review = None
        self.edited = []
        self.active_index = 0
        self.preview_image = None
        self.preview_token = 0
        self.videos = []
        self.title("自动烤肉机")
        self.minsize(865, 610)
        if sys.platform == "win32" and icon.is_file():
            self.iconbitmap(str(icon))
        style = ttk.Style(self)
        style.theme_use("vista" if "vista" in style.theme_names() else "clam")
        style.configure("Workbench.TLabel", font=("Microsoft YaHei UI", 10))
        style.configure("Main.TButton", font=("Microsoft YaHei UI", 11, "bold"), padding=(10, 5))
        style.configure("Treeview", font=("Microsoft YaHei UI", 10), rowheight=25)
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 10, "bold"))
        self.folder = tk.StringVar(value=str(self.root_path / "exports"))
        self.status = tk.StringVar()
        self.video_label = tk.StringVar()
        self.mode = tk.StringVar(value="combined")
        self.timing = tk.StringVar(value="mixed")
        prefs = self.workbench.preferences()
        self.api_window = None
        self.prompt = tk.BooleanVar()
        self.only_flagged = tk.BooleanVar()
        self.confirmed = tk.BooleanVar()
        saved_kind = prefs.get("kind", "mp4_burn")
        self.export_kind = tk.StringVar(value=next((name for name, kind in VIDEO_KINDS.items() if kind == saved_kind), "MP4 硬字幕"))

        self._menus()
        header = tk.Frame(self, background="#DCEBF7")
        header.pack(fill="x")
        tk.Label(header, text="字幕烤肉助手", anchor="w", background="#DCEBF7", foreground="#1C5D8C",
                 font=("Microsoft YaHei UI", 17, "bold"), padx=16, pady=8).pack(side="left")
        ttk.Button(header, text="API 设置…", command=self.api_settings).pack(side="right", padx=12)
        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True, padx=12, pady=(7, 3))
        self.tasks_tab = ttk.Frame(self.tabs, padding=10)
        self.review_tab = ttk.Frame(self.tabs, padding=10)
        self.tabs.add(self.tasks_tab, text="任务")
        self.tabs.add(self.review_tab, text="校对", state="disabled")
        self._task_page(self.tasks_tab)
        self._review_page(self.review_tab)
        ttk.Label(self, textvariable=self.status, style="Workbench.TLabel", wraplength=800).pack(fill="x", padx=15, pady=(2, 8))
        self.links.focus_set()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(50, self.tick)
        self.after(100, self.poll)

    def _menus(self):
        menu = tk.Menu(self, tearoff=False)
        tools = tk.Menu(menu, tearoff=False)
        tools.add_command(label="API 与下载设置…", command=self.api_settings)
        tools.add_command(label="本机工具与模型…", command=self.open_resources)
        tools.add_command(label="翻译词典…", command=self.edit_dictionary)
        advanced = tk.Menu(tools, tearoff=False)
        for label, var, choices in (
            ("识别方式", self.mode, (("语音与画面", "combined"), ("只识别语音", "speech_only"), ("只识别画面", "visual_only"))),
            ("时间轴", self.timing, (("混合", "mixed"), ("按画面", "screen"), ("按语音", "speech"))),
        ):
            options = tk.Menu(advanced, tearoff=False)
            for description, value in choices:
                options.add_radiobutton(label=description, variable=var, value=value)
            advanced.add_cascade(label=label, menu=options)
        advanced.add_checkbutton(label="根据标题和专名提示 Whisper", variable=self.prompt)
        advanced.add_separator()
        advanced.add_command(label="打开完整版…", command=self.open_full)
        tools.add_cascade(label="高级", menu=advanced)
        menu.add_cascade(label="工具", menu=tools)
        self.configure(menu=menu)

    def api_settings(self):
        if self.api_window is not None and self.api_window.winfo_exists():
            self.api_window.lift()
            return
        self.api_window = gui_services.open_settings(self, self.root_path, self.status.set)

    def open_full(self):
        command = [sys.executable]
        if not getattr(sys, "frozen", False):
            command += ["-B", "-X", "utf8", str(Path(__file__).with_name("one_click_roast.py"))]
        subprocess.Popen([*command, "--data-root", str(self.root_path)], cwd=self.root_path)

    def open_resources(self):
        paths = self.workbench.resource_paths()
        win = tk.Toplevel(self)
        win.title("本机工具与模型")
        win.transient(self)
        form = ttk.Frame(win, padding=12)
        form.pack(fill="both", expand=True)
        form.columnconfigure(1, weight=1)
        names = {"ffmpeg": "FFmpeg", "ffprobe": "ffprobe", "asr_engine": "Whisper 程序", "asr_model": "日语听写模型",
                 "vad_model": "Whisper VAD 模型", "ocr_engine": "MagiaTimeline 程序",
                 "translation_engine": "llama-server 程序", "translation_model": "Sakura 翻译模型"}
        ttk.Label(form, text="选用 DeepSeek OCR 时可跳过 MagiaTimeline，选用 DeepSeek 翻译时可跳过 llama-server 和 Sakura。").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))
        feedback = tk.StringVar(master=win)
        buttons = []

        def select(role, value):
            previous = paths[role][1]
            picker = filedialog.askdirectory if previous.get("files") else filedialog.askopenfilename
            chosen = picker(title="选择" + names[role], parent=win)
            if not chosen:
                return
            for button in buttons:
                button.state(["disabled"])
            feedback.set("正在登记并校验文件…")
            def register():
                try:
                    self.workbench.register_path(role, Path(chosen))
                    return True, "已登记" + names[role]
                except (OSError, ValueError) as exc:
                    return False, str(exc)
            def finished(result):
                if win.winfo_exists():
                    ok, message = result
                    if ok:
                        value.set(chosen)
                    feedback.set(message)
                    for button in buttons:
                        button.state(["!disabled"])
            self.background(register, finished)

        for row, (role, name) in enumerate(names.items(), 1):
            value = tk.StringVar(master=win, value=paths[role][1].get("absolute_path") or "尚未登记")
            ttk.Label(form, text=name).grid(row=row, column=0, sticky="w", padx=(0, 8))
            ttk.Entry(form, textvariable=value, state="readonly", width=50).grid(row=row, column=1, sticky="ew", pady=3)
            button = ttk.Button(form, text="选择…", command=lambda key=role, var=value: select(key, var))
            button.grid(row=row, column=2, padx=(8, 0))
            buttons.append(button)
        ttk.Label(form, textvariable=feedback, wraplength=600).grid(row=len(names) + 1, columnspan=3, sticky="w")

    def _tree(self, parent, columns):
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True)
        tree = ttk.Treeview(frame, columns=[item[0] for item in columns], show="headings", selectmode="browse")
        for key, label, width, stretch in columns:
            tree.heading(key, text=label)
            tree.column(key, width=width, stretch=stretch, minwidth=min(width, 65))
        scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        return tree

    def _task_page(self, parent):
        outside = ttk.LabelFrame(parent, text="添加视频", padding=9)
        outside.pack(fill="x", pady=(0, 10))
        outside.columnconfigure(0, weight=1)
        ttk.Label(outside, text="视频链接（一行一个）", style="Workbench.TLabel").grid(row=0, column=0, sticky="w")
        self.links = tk.Text(outside, height=3, width=48, wrap="none", font=("Microsoft YaHei UI", 11))
        self.links.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(4, 6))
        self.links.bind("<Control-Return>", lambda _event: self.start() or "break")
        self.pick_local = ttk.Button(outside, text="选择本地视频…", command=self.pick_videos)
        self.pick_local.grid(row=2, column=1, sticky="e")
        ttk.Label(outside, textvariable=self.video_label, style="Workbench.TLabel").grid(row=2, column=0, sticky="w")
        placement = ttk.Frame(outside)
        placement.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(8, 4))
        ttk.Label(placement, text="输出文件夹", style="Workbench.TLabel").pack(side="left", padx=(0, 8))
        ttk.Entry(placement, textvariable=self.folder).pack(side="left", fill="x", expand=True)
        ttk.Button(placement, text="浏览…", command=self.pick_folder).pack(side="left", padx=7)
        self.start_button = ttk.Button(placement, text="加入并开始", style="Main.TButton", command=self.start)
        self.start_button.pack(side="left")
        self.task_table = self._tree(parent, (("title", "视频标题", 288, True), ("stage", "当前阶段", 139, False),
                                               ("progress", "进度", 80, False), ("elapsed", "阶段用时", 85, False), ("status", "状态", 220, False)))
        self.task_table.bind("<<TreeviewSelect>>", lambda _event: self.task_buttons())
        self.task_table.bind("<Double-1>", lambda _event: self.open_review())
        tools = ttk.Frame(parent)
        tools.pack(fill="x", pady=(7, 0))
        self.task_actions = {}
        for label, call in (("停止", self.stop), ("继续", self.resume), ("打开文件夹", self.open_folder),
                            ("开始校对", self.open_review), ("导出视频…", self.open_review), ("详情", self.show_details)):
            button = ttk.Button(tools, text=label, command=call, state="disabled")
            button.pack(side="left", padx=(0, 5))
            self.task_actions[label] = button

    def _review_page(self, parent):
        header = ttk.Frame(parent)
        header.pack(fill="x", pady=(0, 6))
        self.review_label = tk.StringVar()
        ttk.Label(header, textvariable=self.review_label, font=("Microsoft YaHei UI", 11, "bold")).pack(side="left")
        ttk.Checkbutton(header, text="只看待复核", variable=self.only_flagged, command=self.redraw_review).pack(side="right")
        ttk.Button(header, text="完整报告…", command=self.open_report).pack(side="right", padx=(0, 7))
        self.review_table = self._tree(parent, (("time", "时间", 76, False), ("ja", "日文原文", 260, True), ("zh", "中文译文", 260, True),
                                                ("reason", "复核提示", 185, True)))
        self.review_table.bind("<<TreeviewSelect>>", self.choose_row)
        self.review_table.tag_configure("required", foreground="#B13A12")
        self.review_table.tag_configure("marked", foreground="#1C5D8C")
        editors = ttk.Frame(parent)
        editors.pack(fill="x", pady=6)
        editors.columnconfigure(1, weight=1)
        for row, label in enumerate(("日文", "中文")):
            ttk.Label(editors, text=label, style="Workbench.TLabel").grid(row=row, column=0, sticky="nw", padx=(0, 8))
            widget = tk.Text(editors, height=2, width=48, wrap="word", font=("Microsoft YaHei UI", 10))
            widget.grid(row=row, column=1, sticky="ew", pady=2)
            if row == 0:
                self.ja = widget
            else:
                self.zh = widget
        self.preview = ttk.Label(editors, anchor="center")
        self.preview.grid(row=0, column=2, rowspan=2, padx=(10, 0), sticky="e")
        self.reasons = tk.StringVar()
        ttk.Label(parent, textvariable=self.reasons, wraplength=750, style="Workbench.TLabel").pack(fill="x")
        actions = ttk.Frame(parent)
        actions.pack(fill="x", pady=(6, 0))
        ttk.Button(actions, text="选词加入词典…", command=self.word_from_review).pack(side="left", padx=(0, 6))
        self.save_review_button = ttk.Button(actions, text="保存校对", style="Main.TButton", command=self.save_review)
        self.save_review_button.pack(side="left")
        self.export_button = ttk.Button(actions, text="导出视频", style="Main.TButton", command=self.export_review)
        self.export_button.pack(side="right")
        ttk.Combobox(actions, state="readonly", values=tuple(VIDEO_KINDS), width=11, textvariable=self.export_kind).pack(side="right", padx=6)
        ttk.Checkbutton(actions, text="已人工核对", variable=self.confirmed).pack(side="right")

    def background(self, work, callback, *, action=False, quiet=False):
        if action:
            if self.working:
                return
            self.working = True
            self.task_buttons()
        def invoke():
            try:
                value = work()
            except (ValueError, OSError, KeyError, RuntimeError) as exc:
                self.replies.put((callback, exc, False, action, quiet))
            else:
                self.replies.put((callback, value, True, action, quiet))
        Thread(target=invoke, daemon=True).start()

    def tick(self):
        while True:
            try:
                callback, value, ok, action, quiet = self.replies.get_nowait()
            except Empty:
                break
            if action:
                self.working = False
                self.task_buttons()
            if ok:
                callback(value)
            elif not quiet:
                self.status.set(self.error_message(value.to_dict()) if isinstance(value, ContractError) else str(value))
            elif callback == self._show_rows:
                self.polling = False
        if not self.closing:
            self.after(90, self.tick)

    def poll(self):
        if not self.polling:
            self.polling = True
            self.background(self.workbench.tasks, self._show_rows, quiet=True)
        if not self.closing:
            self.after(1600, self.poll)

    def _show_rows(self, rows):
        self.polling = False
        old_ids = set(self.task_table.get_children())
        self.rows = {row["request_id"]: row for row in rows}
        for key in old_ids - self.rows.keys():
            self.task_table.delete(key)
        for row in rows:
            key = row["request_id"]
            status = STATUS[row["status"]]
            auto = row["workbench"].get("auto_status")
            if row["error"] and row["status"] == "FAILED":
                status = self.error_message(row["error"], row["error"].get("stage"))
            elif auto == "review":
                status = f"字幕已保存，校对后压制（{row['workbench'].get('review_count', 0)} 行提示）"
            elif auto == "exporting":
                status = "正在导出"
            elif auto == "error":
                status = "制作完成，导出需处理"
            elif auto == "done":
                count = row["workbench"].get("review_count", 0)
                status = f"成品已保存，{count} 行建议检查" if count else "成品已保存"
            if row["workbench"].get("delivered_folder"):
                status = "校对稿已导出"
            stage = self.stages.get(row["active_stage"], "")
            if row["active_stage"] == "INPUT" and row["input"]["kind"] == "local_video":
                stage = "正在读取本地视频"
            values = (row["display_name"] or row["input"]["value"], stage, row.get("progress") or "",
                      format_elapsed(row["elapsed_seconds"]), status)
            if key in old_ids:
                self.task_table.item(key, values=values)
            else:
                self.task_table.insert("", "end", iid=key, values=values)
        self.task_buttons()

    def selected(self):
        ids = self.task_table.selection()
        return self.rows.get(ids[0]) if ids else None

    def task_buttons(self):
        row = self.selected()
        state = row["status"] if row else ""
        available = {
            "停止": state == "RUNNING", "继续": state in {"FAILED", "INTERRUPTED", "QUEUED"},
            "打开文件夹": bool(row and row["workbench"].get("folder")), "开始校对": bool(row and row["machine_revision_id"]),
            "导出视频…": bool(row and row["machine_revision_id"]), "详情": bool(row),
        }
        for label, widget in self.task_actions.items():
            widget.configure(state="normal" if available[label] and not self.working else "disabled")
        for widget in (self.start_button, self.save_review_button, self.export_button, self.pick_local, self.links, self.ja, self.zh):
            widget.configure(state="disabled" if self.working else "normal")

    def pick_folder(self):
        folder = filedialog.askdirectory(parent=self, initialdir=self.folder.get(), mustexist=True)
        if folder:
            self.folder.set(folder)

    def pick_videos(self):
        paths = filedialog.askopenfilenames(parent=self, filetypes=[("视频", "*.mp4 *.mkv *.webm *.mov *.avi *.m4v"), ("所有文件", "*.*")])
        if paths:
            self.videos = [Path(p) for p in paths]
            self.video_label.set(f"已选 {len(paths)} 个本地视频")

    def start(self):
        links = [line.strip() for line in self.links.get("1.0", "end").splitlines() if line.strip()]
        local, folder = list(self.videos), Path(self.folder.get().strip().strip('"'))
        if not (links or local):
            self.status.set("请粘贴视频链接或选择本地视频。")
            return
        services = gui_services.read_settings(self.root_path)
        options = {"mode": self.mode.get(), "timing": self.timing.get(), "provider": services["translation"], "ocr_provider": services["ocr"],
                   "prompt": self.prompt.get(), "kind": VIDEO_KINDS[self.export_kind.get()]}
        def added(result):
            submitted, errors = result
            if submitted and not errors:
                self.links.delete("1.0", "end")
                self.videos.clear()
                self.video_label.set("")
            self.status.set(f"已加入 {len(submitted)} 个任务。" + (f" {len(errors)} 项未加入。" if errors else "可关闭窗口，后台会继续制作。"))
            if errors:
                messagebox.showinfo("未加入的任务", "\n".join(errors), parent=self)
            self.polling = False
        self.background(lambda: self.workbench.add(links, local, folder, options), added, action=True)

    def stop(self):
        self.background(self.workbench.stop, lambda _: self.status.set("正在停止当前任务，稍后可继续。"), action=True)

    def resume(self):
        row = self.selected()
        if row:
            folder, kind = Path(self.folder.get().strip().strip('"')), VIDEO_KINDS[self.export_kind.get()]
            work = lambda: self.workbench.resume(row["run_id"], request_id=row["request_id"], folder=folder, kind=kind)
            self.background(work, lambda _: self.status.set("已继续处理。"), action=True)

    def open_folder(self):
        row = self.selected()
        if row:
            directory = row["workbench"].get("delivered_folder") or row["workbench"].get("folder")
            if directory and Path(directory).is_dir():
                os.startfile(directory)

    def show_details(self):
        row = self.selected()
        if not row:
            return
        def details():
            envelope = load_envelope(self.root_path, row["request_id"])
            error = envelope.get("last_error")
            return json.dumps(error, ensure_ascii=False, indent=2) if error else row["workbench"].get("export_error", STATUS[row["status"]])
        self.background(details, lambda text: messagebox.showinfo("任务详情", text, parent=self))

    def edit_dictionary(self):
        try:
            path = self.glossary_path()
            dialog = GlossaryTable(self, path, self.root_path / "settings/glossary.lock")
            if dialog.result:
                self.status.set("词典已保存，下次提交时生效。")
        except (OSError, ValueError) as exc:
            self.status.set(str(exc))

    def open_review(self):
        row = self.selected()
        if not row or not row["machine_revision_id"]:
            return
        self.capture_row()
        if self.review and self.edited != self.review["items"] and not messagebox.askyesno("校对尚未保存", "打开另一份稿子会放弃本次未保存的修改。现在打开吗？", parent=self):
            return
        self.background(lambda: self.workbench.review(row), self._show_review, action=True)

    def _show_review(self, review):
        self.review = review
        self.edited = copy.deepcopy(review["items"])
        self.active_index = 0
        self.confirmed.set(False)
        self.tabs.tab(self.review_tab, state="normal")
        self.tabs.select(self.review_tab)
        self.redraw_review()
        self.status.set("")

    def redraw_review(self):
        if not self.review:
            return
        self.capture_row()
        chosen = str(self.active_index)
        self.active_index = 0
        self.review_table.delete(*self.review_table.get_children())
        ordered = sorted(self.edited, key=lambda r: (not r["required"], not r["reasons"], r["index"]))
        self.review_label.set(f"{len(ordered)} 行 · {sum(bool(r['reasons']) for r in ordered)} 行建议检查")
        for row in ordered:
            if self.only_flagged.get() and not row["reasons"]:
                continue
            tag = "required" if row["required"] else "marked" if row["reasons"] else ""
            time = srt_time(row["start_ms"]).split(",")[0]
            self.review_table.insert("", "end", iid=str(row["index"]),
                values=(time, row["ja"].replace("\n", " "), row["zh"].replace("\n", " "), row["reasons"][0] if row["reasons"] else ""), tags=(tag,))
        items = self.review_table.get_children()
        if items:
            self.review_table.selection_set(chosen if chosen in items else items[0])
        else:
            self._fill_editor(None)

    def capture_row(self):
        if self.active_index:
            row = self.edited[self.active_index - 1]
            row["ja"] = self.ja.get("1.0", "end-1c")
            row["zh"] = self.zh.get("1.0", "end-1c")

    def choose_row(self, _event):
        self.capture_row()
        selected = self.review_table.selection()
        self.active_index = int(selected[0]) if selected else 0
        row = self.edited[self.active_index - 1] if self.active_index else None
        self._fill_editor(row)
        if row:
            self.preview_token += 1
            token, review, at_ms = self.preview_token, self.review, row["start_ms"] + (row["end_ms"] - row["start_ms"]) // 2
            self.after(240, lambda: self._preview_frame(token, review, at_ms))

    def _fill_editor(self, row):
        for field, key in ((self.ja, "ja"), (self.zh, "zh")):
            field.configure(state="normal")
            field.delete("1.0", "end")
            if row:
                field.insert("1.0", row[key])
            if self.working:
                field.configure(state="disabled")
        first = row["reasons"][0] if row and row["reasons"] else ""
        self.reasons.set(first.split("。")[0] + (f"（另有 {len(row['reasons'])-1} 项）" if row and len(row["reasons"]) > 1 else ""))
        self.preview.configure(image="")

    def open_report(self):
        if not self.review:
            return
        folder = project_dir(self.root_path, self.review["project_id"])
        path = folder / "revisions/machine" / self.review["machine"] / "review.html"
        if path.is_file():
            os.startfile(path)

    def _preview_frame(self, token, review, at_ms):
        if token != self.preview_token:
            return
        def show(path):
            if token == self.preview_token:
                image = tk.PhotoImage(file=str(path))
                scale = max(1, (image.width() + 214) // 215, (image.height() + 119) // 120)
                self.preview_image = image.subsample(scale)
                self.preview.configure(image=self.preview_image)
        self.background(lambda: self.workbench.preview(review, at_ms), show, quiet=True)

    def word_from_review(self):
        try:
            source = self.ja.get("sel.first", "sel.last").strip()
        except tk.TclError:
            self.status.set("请在日文框里选中一个词。")
            return
        if not source:
            return
        target = simpledialog.askstring("加入词典", f"{source}\n请输入中文译名。", parent=self)
        if target and target.strip():
            self.background(lambda: self.add_word(self.glossary_path(), source, target.strip()),
                            lambda _: self.status.set("词条已保存。"), action=True)

    def save_review(self):
        if not self.review:
            return
        self.capture_row()
        review, edited = self.review, copy.deepcopy(self.edited)
        self.status.set("正在保存。有修改的日文行会单独重翻。")
        def saved(result):
            self._show_review(result)
            self.status.set("校对稿已保存。")
        self.background(lambda: self.workbench.save_review(review, edited), saved, action=True)

    def export_review(self):
        if not self.review:
            return
        self.capture_row()
        review, edited = self.review, copy.deepcopy(self.edited)
        folder = Path(self.folder.get().strip().strip('"'))
        kind, confirmed = VIDEO_KINDS[self.export_kind.get()], self.confirmed.get()
        if not folder.is_absolute() or not folder.is_dir():
            self.status.set("请先选一个输出文件夹。")
            return
        self.status.set("正在保存并导出。")
        def emit():
            saved = self.workbench.save_review(review, edited)
            same_text = all((row["ja"], row["zh"]) == (viewed["ja"], viewed["zh"])
                            for row, viewed in zip(saved["items"], edited))
            try:
                target = self.workbench.export_review(saved, folder, kind, confirmed and same_text)
            except (OSError, ValueError) as exc:
                return saved, None, exc
            return saved, target, None
        def finished(result):
            review, target, error = result
            self._show_review(review)
            if error:
                text = self.error_message(error.to_dict()) if isinstance(error, ContractError) else str(error)
                self.status.set(f"校对稿已保存。{text}")
            else:
                self.status.set(f"已导出到 {target}")
        self.background(emit, finished, action=True)

    def close(self):
        if self.working:
            self.status.set("当前操作还在保存，请稍后关闭。")
            return
        self.capture_row()
        if self.review and self.edited != self.review["items"] and not messagebox.askyesno("关闭窗口", "有修改尚未保存。仍要关闭吗？", parent=self):
            return
        running = any(row["status"] == "RUNNING" or row["workbench"].get("auto_status") == "exporting" for row in self.rows.values())
        if running and not messagebox.askokcancel("后台继续制作", "关闭窗口后任务会在后台继续。如需暂停，请返回任务列表点「停止」。", parent=self):
            return
        self._destroy_window()

    def _destroy_window(self):
        self.closing = True
        self.destroy()
