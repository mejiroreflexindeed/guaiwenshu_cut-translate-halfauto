// Settings: which recognition model, which translation engine, and where things are. Everything can be found
// automatically or picked with a file dialog; nobody has to type a path.

import { FolderSearch, Wand2, X } from "lucide-react";
import { useState } from "react";
import { api } from "../api";
import { useApp } from "../store";

const PRESETS: Record<string, { base_url: string; model: string }> = {
  DeepSeek: { base_url: "https://api.deepseek.com", model: "deepseek-chat" },
  OpenAI: { base_url: "https://api.openai.com/v1", model: "gpt-4o-mini" },
};

export function SettingsDialog() {
  const stored = useApp((state) => state.app!.settings);
  const [draft, setDraft] = useState<any>(() => JSON.parse(JSON.stringify(stored)));
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState("");
  const close = () => useApp.getState().set({ dialog: null });
  const patch = (path: string[], value: unknown) => {
    const next = JSON.parse(JSON.stringify(draft));
    let node = next;
    for (const part of path.slice(0, -1)) node = node[part];
    node[path[path.length - 1]] = value;
    setDraft(next);
  };

  const pick = async (path: string[], kind: string, title: string) => {
    const result = await api<{ path: string }>("/dialog", "POST", { kind, title });
    if (result.path) patch(path, result.path);
  };
  const detect = async (askFolder: boolean) => {
    let folder: string | undefined;
    if (askFolder) {
      folder = (await api<{ path: string }>("/dialog", "POST", { kind: "folder", title: "在哪个文件夹里查找工具和模型" })).path;
      if (!folder) return;
    }
    setBusy("正在查找…");
    try {
      await api("/settings", "PUT", draft);
      const result = await api<any>("/settings/detect", "POST", { folder });
      setDraft(JSON.parse(JSON.stringify(result.settings)));
      await useApp.getState().loadApp();
      const count = Object.values(result.found as Record<string, string[]>).reduce((sum, list) => sum + list.length, 0);
      useApp.getState().toast(count ? `找到了 ${count} 个可用的工具或模型，空着的项目已经填上。` : "没有找到新的工具或模型。");
    } finally {
      setBusy("");
    }
  };
  const save = async () => {
    setBusy("正在保存…");
    try {
      await api("/settings", "PUT", draft);
      if (key.trim()) await api("/settings/key", "POST", { key });
      await useApp.getState().loadApp();
      close();
    } catch (error) {
      useApp.getState().toast((error as Error).message, "error");
    } finally {
      setBusy("");
    }
  };

  const translate = draft.translate;
  const preset = Object.entries(PRESETS).find(([, value]) => value.base_url === translate.api.base_url)?.[0] ?? "自定义";
  const pathRow = (label: string, path: string[], kind: string, title: string, placeholder = "") => {
    const value = path.reduce((node, part) => node[part], draft) as string;
    return (
      <div className="form-row" style={{ gridTemplateColumns: "110px minmax(0, 1fr) auto" }}>
        <label>{label}</label>
        <input className="field" value={value} placeholder={placeholder} onChange={(event) => patch(path, event.target.value)} />
        <button className="btn" onClick={() => pick(path, kind, title)}>
          选择…
        </button>
      </div>
    );
  };

  return (
    <div className="scrim" onClick={close}>
      <div className="dialog" onClick={(event) => event.stopPropagation()}>
        <header>
          <span className="grow">设置</span>
          <button className="btn ghost icon" onClick={close}>
            <X />
          </button>
        </header>
        <div className="body">
          <div className="row" style={{ marginBottom: 14 }}>
            <button className="btn" disabled={Boolean(busy)} onClick={() => detect(false)}>
              <Wand2 /> 自动查找工具和模型
            </button>
            <button className="btn" disabled={Boolean(busy)} onClick={() => detect(true)}>
              <FolderSearch /> 在指定文件夹里查找…
            </button>
            <span className="muted">{busy}</span>
          </div>

          <h4>语音识别</h4>
          {pathRow("识别模型", ["asr", "model"], "folder", "选择 Whisper 模型所在的文件夹（里面有 model.bin）", "模型文件夹，或 large-v3 这样的名称（首次使用会自动下载）")}
          <div className="form-row" style={{ gridTemplateColumns: "110px minmax(0, 1fr) 110px minmax(0, 1fr)" }}>
            <label>视频的语言</label>
            <select className="field" value={draft.asr.language} onChange={(event) => patch(["asr", "language"], event.target.value)}>
              <option value="ja">日语</option>
              <option value="en">英语</option>
              <option value="ko">韩语</option>
              <option value="zh">中文</option>
              <option value="">自动判断</option>
            </select>
            <label style={{ textAlign: "right" }}>运行在</label>
            <select className="field" value={draft.asr.device} onChange={(event) => patch(["asr", "device"], event.target.value)}>
              <option value="auto">自动（有显卡就用显卡）</option>
              <option value="cpu">只用处理器</option>
            </select>
          </div>
          <div className="form-row" style={{ gridTemplateColumns: "110px minmax(0, 1fr)" }}>
            <label>提示词</label>
            <input className="field" value={draft.asr.prompt} placeholder="可以不填。写上片中常出现的人名、专有名词，能帮识别少听错。" onChange={(event) => patch(["asr", "prompt"], event.target.value)} />
          </div>

          <h4>翻译</h4>
          <div className="row" style={{ marginBottom: 10 }}>
            <label className="row" style={{ gap: 5 }}>
              <input type="radio" checked={translate.engine === "local"} onChange={() => patch(["translate", "engine"], "local")} /> 本机模型（Sakura，不联网、不花钱）
            </label>
            <label className="row" style={{ gap: 5, marginLeft: 14 }}>
              <input type="radio" checked={translate.engine === "api"} onChange={() => patch(["translate", "engine"], "api")} /> 在线接口（DeepSeek 等，可做 AI 复查）
            </label>
          </div>
          {translate.engine === "local" ? (
            <>
              {pathRow("翻译模型", ["translate", "local", "model"], "model", "选择 Sakura 模型文件（.gguf）")}
              {pathRow("llama-server", ["tools", "llama_server"], "program", "选择 llama-server.exe（或旧版的 server.exe）")}
              <div className="hint">显存不够放下整个模型时会自动只放一部分，能跑但会慢一些。</div>
            </>
          ) : (
            <>
              <div className="form-row" style={{ gridTemplateColumns: "110px 130px minmax(0, 1fr)" }}>
                <label>服务</label>
                <select className="field" value={preset} onChange={(event) => PRESETS[event.target.value] && patch(["translate", "api"], { ...translate.api, ...PRESETS[event.target.value] })}>
                  {Object.keys(PRESETS).map((name) => (
                    <option key={name}>{name}</option>
                  ))}
                  <option>自定义</option>
                </select>
                <input className="field" value={translate.api.base_url} placeholder="接口地址" onChange={(event) => patch(["translate", "api", "base_url"], event.target.value)} />
              </div>
              <div className="form-row" style={{ gridTemplateColumns: "110px minmax(0, 1fr)" }}>
                <label>模型名称</label>
                <input className="field" value={translate.api.model} onChange={(event) => patch(["translate", "api", "model"], event.target.value)} />
              </div>
              <div className="form-row" style={{ gridTemplateColumns: "110px minmax(0, 1fr)" }}>
                <label>API 密钥</label>
                <input className="field" value={key} autoComplete="off" spellCheck={false} placeholder={stored.has_api_key ? "已经保存了一个密钥；要更换就在这里粘贴新的" : "在这里粘贴你的密钥"} onChange={(event) => setKey(event.target.value)} />
              </div>
              <div className="hint">密钥只保存在这台电脑上（用你的 Windows 账户加密），保存后不会再显示。在线翻译按服务商的价格计费。</div>
              <label className="row" style={{ gap: 6, marginBottom: 10 }}>
                <input type="checkbox" checked={translate.ai_review} onChange={(event) => patch(["translate", "ai_review"], event.target.checked)} /> 翻译完成后自动做一遍 AI 复查，把可疑的句子列出来
              </label>
            </>
          )}
          <div className="form-row" style={{ gridTemplateColumns: "110px minmax(0, 1fr)", alignItems: "flex-start" }}>
            <label style={{ paddingTop: 5 }}>翻译要求</label>
            <textarea className="field" rows={4} value={translate.requirements} onChange={(event) => patch(["translate", "requirements"], event.target.value)} />
          </div>
          <div className="hint">翻译要求只对在线接口生效；本机 Sakura 模型有自己固定的风格。</div>

          <h4>位置和工具</h4>
          {pathRow("项目保存在", ["projects_root"], "folder", "新项目保存在哪个文件夹")}
          {pathRow("FFmpeg", ["tools", "ffmpeg"], "program", "选择 ffmpeg.exe")}
          {pathRow("ffprobe", ["tools", "ffprobe"], "program", "选择 ffprobe.exe")}
          <div className="form-row" style={{ gridTemplateColumns: "110px minmax(0, 1fr)" }}>
            <label>下载代理</label>
            <input className="field" value={draft.network.proxy} placeholder="可以不填。例如 http://127.0.0.1:7890，用于下载视频和访问在线接口" onChange={(event) => patch(["network", "proxy"], event.target.value)} />
          </div>
        </div>
        <footer>
          <button className="btn" onClick={close}>
            取消
          </button>
          <button className="btn primary" disabled={Boolean(busy)} onClick={save}>
            保存
          </button>
        </footer>
      </div>
    </div>
  );
}
