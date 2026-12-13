// The one working screen: preview and panel on the left, subtitle table on the right, timeline below.

import { ArrowLeft, Check, CircleStop, Download, Keyboard, Loader, Pause, Play, Redo2, Settings, Undo2, X } from "lucide-react";
import { useEffect, useState } from "react";
import { api, Job } from "../api";
import * as actions from "../lib/actions";
import { player } from "../lib/player";
import { activeJobs, useApp } from "../store";
import { CueList } from "./CueList";
import { PlayerView } from "./Player";
import { SidePanel } from "./SidePanel";
import { Timeline } from "./Timeline";

const STAGES = [
  { key: "asr", label: "识别" },
  { key: "translate", label: "翻译" },
  { key: "review", label: "AI 复查" },
];

export function Workspace() {
  const dialog = useApp((state) => state.dialog);
  useShortcuts();
  return (
    <div className="workspace">
      <TopBar />
      <div className="main">
        <div className="left">
          <PlayerView />
          <SidePanel />
        </div>
        <CueList />
      </div>
      <Timeline />
      <StatusBar />
      {dialog === "export" && <ExportPopover />}
      {dialog === "shortcuts" && <Shortcuts />}
    </div>
  );
}

// --------------------------------------------------------------------------- top bar

function TopBar() {
  const project = useApp((state) => state.project)!;
  const jobs = useApp((state) => state.jobs);
  const cueCount = useApp((state) => state.cues.length);
  const reached = useApp((state) => (state.cues.length ? state.cues[state.cues.length - 1].end : 0));
  const [renaming, setRenaming] = useState(false);
  const running = activeJobs(jobs, project.id);
  const pipeline = running.find((job) => job.kind === "pipeline");
  const untranslated = project.cue_count - project.translated_count;
  const unfinished = project.stages.asr !== "done" || untranslated > 0;
  const hasAudio = project.audio_index !== null && project.audio_index !== undefined;

  const stageState = (key: string): { state: string; progress: number } => {
    const step = pipeline?.steps.find((item) => item.key === key);
    if (step?.status === "running") return { state: "running", progress: step.progress };
    if (project.stages[key] === "done") return { state: "done", progress: 1 };
    if (project.stages[key] === "partial") {
      // how far it got before it was stopped: recognition by the time reached, translation by the lines done
      const share = key === "asr" ? reached / Math.max(1, project.media?.duration_ms ?? 0) : key === "translate" ? project.translated_count / Math.max(1, project.cue_count) : 0;
      return { state: "stopped", progress: Math.min(1, share) };
    }
    return { state: "waiting", progress: 0 };
  };

  return (
    <div className="topbar">
      <button className="btn ghost icon" title="回到项目列表" onClick={() => useApp.getState().closeProject()}>
        <ArrowLeft />
      </button>
      {renaming ? (
        <input
          className="field title-input"
          autoFocus
          defaultValue={project.name}
          onBlur={(event) => (setRenaming(false), event.target.value.trim() && event.target.value !== project.name && void useApp.getState().patchProject({ name: event.target.value }))}
          onKeyDown={(event) => (event.key === "Enter" || event.key === "Escape") && event.currentTarget.blur()}
        />
      ) : (
        <div className="title" title="点击改名" onClick={() => setRenaming(true)}>
          {project.name}
        </div>
      )}
      <div className="stages">
        {STAGES.filter((stage) => stage.key !== "review" || project.stages.review || pipeline?.steps.some((step) => step.key === "review")).map((stage, index) => {
          const { state, progress } = stageState(stage.key);
          return (
            <div key={stage.key} className="row" style={{ gap: 4 }}>
              {index > 0 && <div className="stage-sep" />}
              <div className={`stage ${state}`} title={state === "stopped" ? "没有做完，可以继续" : undefined}>
                {state === "running" && <div className="fill" style={{ width: `${progress * 100}%` }} />}
                {state === "done" ? <Check /> : state === "running" ? <Loader className="spin" /> : null}
                <span>
                  {stage.label}
                  {state === "running" ? ` ${Math.round(progress * 100)}%` : state === "stopped" ? ` 做到 ${Math.round(progress * 100)}%` : ""}
                </span>
              </div>
            </div>
          );
        })}
      </div>
      {pipeline ? (
        <button className="btn" onClick={() => useApp.getState().cancelJob(pipeline.id)}>
          <CircleStop /> 停止
        </button>
      ) : unfinished && hasAudio ? (
        <button className="btn primary" title="接着做还没完成的识别和翻译，已完成的不会重做" onClick={() => useApp.getState().run("pipeline")}>
          <Play /> {cueCount ? "继续自动处理" : "开始自动处理"}
        </button>
      ) : null}
      <span className="grow" />
      <button className="btn ghost icon" disabled={!project.history.undo} title={project.history.undo ? `撤销：${project.history.undo}（Ctrl+Z）` : "没有可撤销的操作"} onClick={() => useApp.getState().undo()}>
        <Undo2 />
      </button>
      <button className="btn ghost icon" disabled={!project.history.redo} title={project.history.redo ? `重做：${project.history.redo}（Ctrl+Y）` : "没有可重做的操作"} onClick={() => useApp.getState().redo()}>
        <Redo2 />
      </button>
      <button className="btn ghost icon" title="快捷键（?）" onClick={() => useApp.getState().set({ dialog: "shortcuts" })}>
        <Keyboard />
      </button>
      <button className="btn ghost icon" title="设置" onClick={() => useApp.getState().set({ dialog: "settings" })}>
        <Settings />
      </button>
      <button className="btn primary" disabled={!cueCount} onClick={() => useApp.getState().set({ dialog: "export" })}>
        <Download /> 导出
      </button>
    </div>
  );
}

// --------------------------------------------------------------------------- status bar

function StatusBar() {
  const project = useApp((state) => state.project)!;
  const jobs = useApp((state) => state.jobs);
  const summary = useApp((state) => state.issueSummary);
  const gpu = useApp((state) => state.app?.settings.gpu);
  const models = useApp((state) => state.models);
  const running = activeJobs(jobs, project.id);
  const held = [models.asr ? "识别模型" : "", models.llm ? "翻译模型" : ""].filter(Boolean).join("和");
  const release = async () => {
    try {
      await api("/models/release", "POST");
    } catch (error) {
      useApp.getState().toast((error as Error).message, "error");
    }
  };
  // the automatic run is what the user is waiting for, so it is the one shown; other work is counted beside it
  const current: Job | undefined = running.find((job) => job.status === "running" && job.kind === "pipeline") ?? running.find((job) => job.status === "running") ?? running[0];
  const others = running.length - (current ? 1 : 0);
  return (
    <div className="status">
      {current ? (
        <div className="job">
          <Loader size={13} className="spin" />
          <span className="msg">
            {current.title}：{current.message}
          </span>
          <div className={`bar ${current.progress === null || current.status === "queued" ? "indeterminate" : ""}`}>
            <i style={{ width: `${(current.progress ?? 0) * 100}%` }} />
          </div>
          {others > 0 && <span>另有 {others} 项任务</span>}
          <button className="btn ghost icon" style={{ height: 22, width: 22 }} title="停止这项任务（已完成的部分会保留）" onClick={() => useApp.getState().cancelJob(current.id)}>
            <X />
          </button>
        </div>
      ) : (
        <div className="job">
          <Check size={13} style={{ color: "var(--ok)" }} />
          <span>所有改动已自动保存</span>
        </div>
      )}
      <span>
        {project.cue_count} 条字幕 · 已翻译 {project.translated_count}
        {summary.cues ? ` · ${summary.cues} 条需要看看` : ""}
      </span>
      {held && !current && (
        <span className="row" style={{ gap: 4 }} title="模型留在显存里，下次用不必重新加载；空闲 3 分钟后会自动释放">
          {held}占用显存中
          <button className="btn ghost" style={{ height: 20, padding: "0 6px", fontSize: 12 }} onClick={release}>
            立即释放
          </button>
        </span>
      )}
      {gpu && <span title="识别和本机翻译使用这块显卡">{gpu.name.replace("NVIDIA GeForce ", "")}</span>}
    </div>
  );
}

// --------------------------------------------------------------------------- export

function ExportPopover() {
  const project = useApp((state) => state.project)!;
  const [mode, setMode] = useState<"burn" | "soft" | "files">("burn");
  const [height, setHeight] = useState(0);
  const [formats, setFormats] = useState<string[]>(["zh.srt", "ja.srt"]);
  const [folder, setFolder] = useState("");
  const close = () => useApp.getState().set({ dialog: null });
  const hasVideo = Boolean(project.media?.video);
  const errors = useApp((state) => state.issueSummary.error);

  const go = async () => {
    const state = useApp.getState();
    if (mode === "files") {
      const result = await state.run("subtitles", { formats, folder: folder || undefined });
      if (result?.files?.length) {
        state.toast(`已导出 ${result.files.length} 个字幕文件。`, "ok");
        void api("/reveal", "POST", { path: result.files[0], exported: true }).catch(() => undefined);
      }
    } else {
      await state.run("export", { mode, height: height || undefined, folder: folder || undefined });
    }
    close();
  };
  const pick = async () => {
    const { path } = await api<{ path: string }>("/dialog", "POST", { kind: "folder", title: "导出到哪个文件夹" });
    if (path) setFolder(path);
  };
  const toggle = (kind: string) => setFormats(formats.includes(kind) ? formats.filter((item) => item !== kind) : [...formats, kind]);

  return (
    <>
      <div style={{ position: "fixed", inset: 0, zIndex: 39 }} onClick={close} />
      <div className="popover">
        {[
          { key: "burn" as const, name: "带字幕的视频（MP4）", desc: "字幕压进画面，发到哪里都能看。和预览里看到的一样。", off: !hasVideo },
          { key: "soft" as const, name: "原画质 + 字幕轨（MKV）", desc: "不重新编码，几秒完成；字幕可以在播放器里开关。", off: false },
          { key: "files" as const, name: "只要字幕文件", desc: "SRT / ASS，给别的软件或平台用。", off: false },
        ].map((option) => (
          <div key={option.key} className={`option ${mode === option.key ? "on" : ""}`} style={option.off ? { opacity: 0.4, pointerEvents: "none" } : undefined} onClick={() => setMode(option.key)}>
            <input type="radio" checked={mode === option.key} readOnly />
            <div>
              <div className="name">{option.name}</div>
              <div className="desc">{option.desc}</div>
            </div>
          </div>
        ))}
        {mode === "burn" && (
          <div className="form-row" style={{ marginTop: 10 }}>
            <label>清晰度</label>
            <select className="field" value={height} onChange={(event) => setHeight(Number(event.target.value))}>
              <option value={0}>和原视频一样</option>
              <option value={1080}>1080p</option>
              <option value={720}>720p</option>
            </select>
          </div>
        )}
        {mode === "files" && (
          <div className="row" style={{ flexWrap: "wrap", margin: "10px 0", gap: 12 }}>
            {[["zh.srt", "中文 SRT"], ["ja.srt", "日文 SRT"], ["双语.srt", "双语 SRT"], ["ass", "带样式的 ASS"], ["zh.vtt", "中文 VTT"]].map(([kind, label]) => (
              <label key={kind} className="row" style={{ gap: 4 }}>
                <input type="checkbox" checked={formats.includes(kind)} onChange={() => toggle(kind)} /> {label}
              </label>
            ))}
          </div>
        )}
        <div className="row" style={{ margin: "10px 0 12px" }}>
          <span className="muted grow" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={folder || "项目文件夹里的“导出”"}>
            保存到：{folder || "项目文件夹里的“导出”"}
          </span>
          <button className="btn ghost" onClick={pick}>
            更改…
          </button>
        </div>
        {errors > 0 && <div className="muted" style={{ marginBottom: 10, color: "var(--warn)" }}>还有 {errors} 处标红的问题没处理（比如没有译文的句子），可以照样导出。</div>}
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button className="btn" onClick={close}>
            取消
          </button>
          <button className="btn primary" disabled={mode === "files" && !formats.length} onClick={go}>
            <Download /> 导出
          </button>
        </div>
      </div>
    </>
  );
}

// --------------------------------------------------------------------------- shortcuts

const SHORTCUTS: [string, string][] = [
  ["空格", "播放 / 暂停"], ["Ctrl + 空格", "只播放选中的这一句"], ["↑ / ↓", "上一条 / 下一条字幕"], ["← / →", "后退 / 前进 1 秒（Shift：5 秒）"],
  ["Enter", "编辑译文（再按 Enter 保存并到下一条）"], ["Tab", "编辑时在原文和译文之间切换"], ["Esc", "放弃这次编辑"], ["Shift + Enter", "编辑时换行"],
  ["Ctrl + Z / Y", "撤销 / 重做"], ["Delete", "删除选中的字幕"], ["S", "在播放位置拆分"], ["M", "合并选中的字幕"],
  ["N", "在播放位置新建字幕"], ["[ / ]", "把起点 / 终点设到播放位置"], [", / .", "整条前移 / 后移 0.1 秒"], ["Ctrl + R", "重新翻译选中的句子"],
  ["Ctrl + Shift + R", "重新识别选中的句子"], ["F8 / Shift + F8", "下一个 / 上一个需要看的问题"], ["Ctrl + F", "搜索"], ["Ctrl + E", "导出"],
];

function Shortcuts() {
  const close = () => useApp.getState().set({ dialog: null });
  return (
    <div className="scrim" onClick={close}>
      <div className="dialog" onClick={(event) => event.stopPropagation()}>
        <header>
          <span className="grow">快捷键</span>
          <button className="btn ghost icon" onClick={close}>
            <X />
          </button>
        </header>
        <div className="body">
          <div className="shortcut-grid">
            {SHORTCUTS.map(([keys, what]) => (
              <div key={keys}>
                <span>{what}</span>
                <span className="kbd">{keys}</span>
              </div>
            ))}
          </div>
          <div className="hint" style={{ marginTop: 14 }}>时间轴：滚轮左右移动，Ctrl + 滚轮缩放；拖动字幕块改时间，拖边缘改起止点；双击字幕块直接编辑。</div>
        </div>
      </div>
    </div>
  );
}

function useShortcuts() {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const state = useApp.getState();
      const target = event.target as HTMLElement;
      const typing = target.tagName === "TEXTAREA" || target.tagName === "INPUT" || target.tagName === "SELECT";
      const ctrl = event.ctrlKey || event.metaKey;
      if (state.dialog && event.key === "Escape") return state.set({ dialog: null });
      if (typing) {
        if (ctrl && event.key === " ") (event.preventDefault(), actions.playSelected());
        return;
      }
      const handled = () => event.preventDefault();
      if (ctrl && event.key.toLowerCase() === "z") return handled(), void (event.shiftKey ? state.redo() : state.undo());
      if (ctrl && event.key.toLowerCase() === "y") return handled(), void state.redo();
      if (ctrl && event.key.toLowerCase() === "r") return handled(), event.shiftKey ? actions.rerecogniseSelected() : actions.retranslateSelected();
      if (ctrl && event.key.toLowerCase() === "a") return handled(), state.selectMany(state.cues.map((cue) => cue.id));
      if (ctrl && event.key.toLowerCase() === "f") return handled(), document.getElementById("cue-search")?.focus();
      if (ctrl && event.key.toLowerCase() === "e") return handled(), state.set({ dialog: "export" });
      if (ctrl && event.key === " ") return handled(), actions.playSelected();
      if (ctrl || event.altKey) return;
      switch (event.key) {
        case " ": return handled(), player.toggle();
        case "ArrowUp": return handled(), actions.stepCue(-1);
        case "ArrowDown": return handled(), actions.stepCue(1);
        case "ArrowLeft": return handled(), player.seek(player.time - (event.shiftKey ? 5000 : 1000));
        case "ArrowRight": return handled(), player.seek(player.time + (event.shiftKey ? 5000 : 1000));
        case "Enter": {
          const id = state.selection[0];
          if (id) (handled(), state.setEditing({ id, field: "target" }));
          return;
        }
        case "Escape": return state.select(null);
        case "Delete": return handled(), actions.deleteSelected();
        case "s": case "S": return handled(), actions.splitAtPlayhead();
        case "m": case "M": return handled(), actions.mergeSelected();
        case "n": case "N": return handled(), actions.insertAtPlayhead();
        case "[": return handled(), actions.edgeToPlayhead("start");
        case "]": return handled(), actions.edgeToPlayhead("end");
        case ",": return handled(), actions.nudge("both", -100);
        case ".": return handled(), actions.nudge("both", 100);
        case "F8": return handled(), actions.stepIssue(event.shiftKey ? -1 : 1);
        case "?": return state.set({ dialog: "shortcuts" });
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
}

void Pause;
