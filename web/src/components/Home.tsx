// The start screen: one obvious thing to do (give it a video), then the projects worked on before.

import { FolderOpen, Link2, Settings, Trash2, Upload, Wand2 } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../api";
import { clock } from "../lib/player";
import { useApp } from "../store";

function ago(seconds: number): string {
  const delta = Date.now() / 1000 - seconds;
  if (delta < 90) return "刚刚";
  if (delta < 3600) return `${Math.round(delta / 60)} 分钟前`;
  if (delta < 86400) return `${Math.round(delta / 3600)} 小时前`;
  return `${Math.round(delta / 86400)} 天前`;
}

export function Home() {
  const app = useApp((state) => state.app)!;
  const [url, setUrl] = useState("");
  const [auto, setAuto] = useState(true);
  const [busy, setBusy] = useState(false);
  const [over, setOver] = useState(false);
  const missing = app.settings.environment.filter((item: any) => !item.ok);

  const create = async (body: Record<string, unknown>) => {
    const { showProject, toast } = useApp.getState();
    setBusy(true);
    try {
      showProject(await api("/projects", "POST", { ...body, start: auto }));
    } catch (error) {
      toast((error as Error).message, "error");
    } finally {
      setBusy(false);
    }
  };

  const choose = async () => {
    const { path } = await api<{ path: string }>("/dialog", "POST", { kind: "video", title: "选择要处理的视频" });
    if (path) await create({ path });
  };

  const openFolder = async () => {
    const { path } = await api<{ path: string }>("/dialog", "POST", { kind: "folder", title: "选择一个项目文件夹", initial: app.settings.projects_root });
    if (!path) return;
    try {
      useApp.getState().showProject(await api("/projects/open", "POST", { dir: path }));
    } catch (error) {
      useApp.getState().toast((error as Error).message, "error");
    }
  };

  const [searching, setSearching] = useState(false);
  const detect = async (unasked = false) => {
    const { toast, loadApp } = useApp.getState();
    setSearching(true);
    try {
      await api("/settings/detect", "POST", {});
      await loadApp();
      const left = (useApp.getState().app?.settings.environment ?? []).filter((item: any) => !item.ok);
      if (!left.length) toast("需要的工具和模型都找到了，可以开始了。", "ok");
      else if (!unasked) toast(`还没找到：${left.map((item: any) => item.label).join("、")}。点“手动指定”可以自己选。`, "error");
    } catch (error) {
      toast((error as Error).message, "error");
    } finally {
      setSearching(false);
    }
  };

  useEffect(() => {
    // first start: look for FFmpeg and the models once without being asked, so most people never see a settings page
    if (missing.length && !sessionStorage.getItem("roast-looked")) {
      sessionStorage.setItem("roast-looked", "1");
      void detect(true);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    // the desktop window passes real paths of dropped files (a plain browser page is not allowed to see them)
    const dropped = (event: Event) => {
      const paths = (event as CustomEvent<string[]>).detail;
      if (paths?.[0]) void create({ path: paths[0] });
    };
    window.addEventListener("roast-drop", dropped);
    return () => window.removeEventListener("roast-drop", dropped);
  });

  return (
    <div className="home">
      <div className="wide">
        <div className="row" style={{ alignItems: "flex-start" }}>
          <div className="grow">
            <h1>烤肉工作台</h1>
            <div className="lead">给它一个视频：自动识别语音、翻译成字幕，你来检查和修改，然后导出成片。</div>
          </div>
          <button className="btn ghost" onClick={() => useApp.getState().set({ dialog: "settings" })}>
            <Settings /> 设置
          </button>
        </div>

        <div
          className={`drop ${over ? "over" : ""}`}
          onDragOver={(event) => {
            event.preventDefault();
            setOver(true);
          }}
          onDragLeave={() => setOver(false)}
          onDrop={(event) => {
            event.preventDefault();
            setOver(false);
          }}
        >
          <div className="big-line">把视频拖到这里</div>
          <button className="btn primary big" disabled={busy} onClick={choose}>
            <Upload /> 选择视频…
          </button>
          <div className="or">或者粘贴一个视频地址</div>
          <div className="url">
            <input
              className="field grow"
              placeholder="https://…"
              value={url}
              onChange={(event) => setUrl(event.target.value)}
              onKeyDown={(event) => event.key === "Enter" && url.trim() && void create({ url: url.trim() })}
            />
            <button className="btn" disabled={busy || !/^https?:\/\//.test(url.trim())} onClick={() => create({ url: url.trim() })}>
              <Link2 /> 下载并开始
            </button>
          </div>
          <div className="choices">
            <label>
              <input type="checkbox" checked={auto} onChange={(event) => setAuto(event.target.checked)} />
              导入后自动识别并翻译
            </label>
            <span>
              日语 → {app.settings.translate.target} · {app.settings.translate.engine === "local" ? "本机翻译模型" : "在线翻译接口"}
            </span>
          </div>
        </div>

        {missing.length > 0 && (
          <div className="notice">
            <div className="items">
              <div style={{ fontWeight: 600, marginBottom: 4 }}>开始之前还差这几样：</div>
              {missing.map((item: any) => (
                <div key={item.key}>
                  · {item.label}：<span className="muted">{item.detail}</span>
                </div>
              ))}
            </div>
            <button className="btn" disabled={busy || searching} onClick={() => detect()}>
              <Wand2 /> {searching ? "正在这台电脑上查找…" : "自动查找"}
            </button>
            <button className="btn" onClick={() => useApp.getState().set({ dialog: "settings" })}>
              手动指定…
            </button>
          </div>
        )}

        <div className="recent">
          <h2>
            <span className="grow">最近的项目</span>
            <button className="btn ghost" onClick={openFolder}>
              <FolderOpen /> 打开项目文件夹…
            </button>
          </h2>
          {app.projects.length === 0 && <div className="empty">还没有项目。选一个视频就会在“{app.settings.projects_root}”里建立一个。</div>}
          {app.projects.map((entry) => (
            <div key={entry.id} className="recent-item" onClick={() => useApp.getState().openProject(entry.id)}>
              <div className="grow">
                <div className="name">{entry.name}</div>
                <div className="muted" style={{ fontSize: 12 }}>
                  {entry.duration_ms ? clock(entry.duration_ms, false) + " · " : ""}
                  {ago(entry.opened)}打开 · {entry.dir}
                </div>
              </div>
              <button
                className="btn ghost icon danger remove"
                title="从列表里移除（不会删除任何文件）"
                onClick={async (event) => {
                  event.stopPropagation();
                  try {
                    await api(`/projects/${entry.id}`, "DELETE");
                  } catch (error) {
                    useApp.getState().toast((error as Error).message, "error");
                  }
                  await useApp.getState().loadApp();
                }}
              >
                <Trash2 />
              </button>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
