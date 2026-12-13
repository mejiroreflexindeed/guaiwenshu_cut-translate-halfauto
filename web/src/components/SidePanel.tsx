// The panel under the preview: what needs a look, the glossary, the subtitle style, and the project's own settings.

import { BookOpen, CircleAlert, FolderOpen, Palette, Plus, SlidersHorizontal, Sparkles, Trash2, Upload } from "lucide-react";
import { useMemo, useState } from "react";
import { api, Cue, Issue, Style, Term } from "../api";
import { goToCue } from "../lib/actions";
import { clock } from "../lib/player";
import { Panel, useApp } from "../store";

const FIX_LABEL: Record<string, string> = { translate: "重新翻译", rerecognize: "重新识别", trim: "消除重叠", extend: "延长显示", split: "去拆分", apply: "采纳建议" };

export function SidePanel() {
  const panel = useApp((state) => state.panel);
  const summary = useApp((state) => state.issueSummary);
  const tabs: { key: Panel; label: string; icon: JSX.Element }[] = [
    { key: "issues", label: "需要看看", icon: <CircleAlert size={14} /> },
    { key: "terms", label: "术语", icon: <BookOpen size={14} /> },
    { key: "style", label: "样式", icon: <Palette size={14} /> },
    { key: "project", label: "项目", icon: <SlidersHorizontal size={14} /> },
  ];
  return (
    <div className="side">
      <div className="tabs">
        {tabs.map((tab) => (
          <button key={tab.key} className={`tab ${panel === tab.key ? "on" : ""}`} onClick={() => useApp.getState().set({ panel: tab.key })}>
            {tab.icon}
            {tab.label}
            {tab.key === "issues" && summary.cues > 0 && <span className={`badge ${summary.error ? "error" : "warn"}`}>{summary.cues}</span>}
          </button>
        ))}
      </div>
      <div className="panel-body">
        {panel === "issues" && <Issues />}
        {panel === "terms" && <Terms />}
        {panel === "style" && <StylePanel />}
        {panel === "project" && <ProjectPanel />}
      </div>
    </div>
  );
}

// --------------------------------------------------------------------------- findings

function Issues() {
  const cues = useApp((state) => state.cues);
  const issues = useApp((state) => state.issues);
  const selection = useApp((state) => state.selection);
  const project = useApp((state) => state.project)!;
  const engine = useApp((state) => state.app?.settings.translate.engine);
  const candidates = useApp((state) => state.candidates);
  const flagged = useMemo(() => cues.map((cue, index) => ({ cue, index, list: issues[cue.id] })).filter((item) => item.list?.length), [cues, issues]);
  const byFix = (fix: string) => flagged.filter((item) => item.list!.some((issue) => issue.fix === fix)).map((item) => item.cue.id);
  const toTranslate = byFix("translate");
  const timing = flagged.flatMap((item) => item.list!.filter((issue) => issue.fix === "trim" || issue.fix === "extend").map((issue) => ({ cue: item.cue, fix: issue.fix! })));

  const fix = async (cue: Cue, issue: Issue) => {
    const state = useApp.getState();
    if (issue.fix === "translate") return void state.run("translate", { cue_ids: [cue.id] });
    if (issue.fix === "rerecognize") return void state.run("recognise", { cue_ids: [cue.id] });
    if (issue.fix === "split") return goToCue(cue);
    try {
      state.applyChange(await api(`/projects/${project.id}/fix`, "POST", { cue_id: cue.id, fix: issue.fix }));
    } catch (error) {
      state.toast((error as Error).message, "error");
    }
  };
  const fixTiming = async () => {
    for (const item of timing) {
      try {
        useApp.getState().applyChange(await api(`/projects/${project.id}/fix`, "POST", { cue_id: item.cue.id, fix: item.fix }));
      } catch {
        /* the cue changed meanwhile */
      }
    }
  };
  const dismiss = async (cue: Cue, issue: Issue) => {
    useApp.getState().applyChange(await api(`/projects/${project.id}/dismiss`, "POST", { cue_id: cue.id, rule: issue.rule }));
  };

  if (!cues.length) return <div className="empty">字幕出来以后，这里会列出值得你看一眼的地方：没把握的识别、可疑的翻译、太快或重叠的时间。</div>;
  return (
    <>
      <div className="row" style={{ marginBottom: 10, flexWrap: "wrap" }}>
        {toTranslate.length > 0 && (
          <button className="btn" onClick={() => useApp.getState().run("translate", { cue_ids: toTranslate })}>
            重新翻译有问题的 {toTranslate.length} 句
          </button>
        )}
        {timing.length > 0 && (
          <button className="btn" onClick={fixTiming}>
            一键修好 {timing.length} 处时间
          </button>
        )}
        <button className="btn" title={engine === "api" ? "让大模型逐句对照原文检查译文" : "需要在设置里选用在线翻译接口"} onClick={() => useApp.getState().run("review", selection.length > 1 ? { cue_ids: selection } : {})}>
          <Sparkles /> AI 复查{selection.length > 1 ? `选中的 ${selection.length} 句` : ""}
        </button>
      </div>
      {candidates.length > 0 && (
        <button className="btn ghost" style={{ marginBottom: 8 }} onClick={() => useApp.getState().set({ panel: "terms" })}>
          <BookOpen /> 有 {candidates.length} 个像名字的词还没有固定译法，去“术语”里定一下
        </button>
      )}
      {flagged.length === 0 && <div className="empty">没有发现需要处理的问题。</div>}
      {flagged.slice(0, 300).map(({ cue, index, list }) => (
        <div key={cue.id} className={`issue ${selection.includes(cue.id) ? "on" : ""}`} onClick={() => goToCue(cue)}>
          <div className="head">
            <span>#{index + 1}</span>
            <span>{clock(cue.start)}</span>
            <span className="grow" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{cue.source}</span>
          </div>
          {list!.map((issue, number) => (
            <div key={number}>
              <div className="row" style={{ alignItems: "flex-start", gap: 7, marginTop: 5 }}>
                <span className={`dot ${issue.severity}`} style={{ marginTop: 6 }} />
                <div className="grow">
                  <div className="text">{issue.message}</div>
                  {issue.suggestion && <div className="suggest">{issue.suggestion}</div>}
                </div>
              </div>
              <div className="acts" style={{ marginLeft: 15 }}>
                {issue.fix && (
                  <button className="btn" onClick={(event) => (event.stopPropagation(), void fix(cue, issue))}>
                    {FIX_LABEL[issue.fix] ?? issue.fix}
                  </button>
                )}
                <button className="btn ghost" title="这一条没问题，不再提示" onClick={(event) => (event.stopPropagation(), void dismiss(cue, issue))}>
                  没问题
                </button>
              </div>
            </div>
          ))}
        </div>
      ))}
      {flagged.length > 300 && <div className="empty">还有 {flagged.length - 300} 条，处理完前面的会继续显示。</div>}
    </>
  );
}

// --------------------------------------------------------------------------- glossary

function Terms() {
  const terms = useApp((state) => state.terms);
  const project = useApp((state) => state.project)!;
  const [draft, setDraft] = useState({ source: "", target: "", kind: "term" as Term["kind"], scope: "shared" as Term["scope"] });
  const [query, setQuery] = useState("");
  const [pending, setPending] = useState<{ ids: string[]; word: string } | null>(null);
  const candidates = useApp((state) => state.candidates);
  const [names, setNames] = useState<Record<string, string>>({});
  const [visits, setVisits] = useState<Record<string, number>>({});
  const [allCandidates, setAllCandidates] = useState(false);
  const shown = terms.filter((term) => !query || term.source.includes(query) || term.target.includes(query));

  const save = async (term: Partial<Term>, fromForm = true) => {
    const state = useApp.getState();
    try {
      const result = await api<any>(`/projects/${project.id}/terms`, "POST", term);
      state.set({ terms: result.terms, issues: result.issues, issueSummary: result.issue_summary });
      if (result.affected.length) setPending({ ids: result.affected, word: term.kind === "asr_fix" ? term.target! : term.source! });
      if (fromForm) setDraft({ ...draft, source: "", target: "" });
      state.loadCandidates();
    } catch (error) {
      state.toast((error as Error).message, "error");
    }
  };
  const remove = async (term: Term) => {
    const result = await api<any>(`/projects/${project.id}/terms/${term.id}`, "DELETE");
    useApp.getState().set({ terms: result.terms, issues: result.issues, issueSummary: result.issue_summary });
    useApp.getState().loadCandidates();
  };
  // each click on a suggested word shows its next occurrence
  const visit = (word: string, ids: string[]) => {
    const turn = (visits[word] ?? -1) + 1;
    const cue = useApp.getState().cues.find((item) => item.id === ids[turn % ids.length]);
    if (cue) goToCue(cue);
    setVisits({ ...visits, [word]: turn });
  };
  const importFile = async () => {
    const { path } = await api<{ path: string }>("/dialog", "POST", { kind: "glossary", title: "选择词典文件（旧版的 translation_glossary.json、dict_gpt.txt、dict_pre.txt 都可以）" });
    if (!path) return;
    try {
      const result = await api<any>(`/projects/${project.id}/terms/import`, "POST", { path });
      useApp.getState().set({ terms: result.terms });
      useApp.getState().toast(`导入了 ${result.imported} 条。`, "ok");
    } catch (error) {
      useApp.getState().toast((error as Error).message, "error");
    }
  };

  return (
    <>
      <div className="muted" style={{ marginBottom: 8 }}>
        固定的人名和术语译法，翻译时会遵守，译文没照做会被标出来。“识别纠错”用来改正总被听错的词。
      </div>
      <div className="row" style={{ marginBottom: 6 }}>
        <input className="field grow" placeholder={draft.kind === "term" ? "日文原词" : "被听错成的写法"} value={draft.source} onChange={(event) => setDraft({ ...draft, source: event.target.value })} />
        <span className="muted">→</span>
        <input
          className="field grow"
          placeholder={draft.kind === "term" ? "固定译法" : "正确的日文"}
          value={draft.target}
          onChange={(event) => setDraft({ ...draft, target: event.target.value })}
          onKeyDown={(event) => event.key === "Enter" && draft.source.trim() && draft.target.trim() && void save(draft)}
        />
      </div>
      <div className="row" style={{ marginBottom: 12 }}>
        <select className="field" value={draft.kind} onChange={(event) => setDraft({ ...draft, kind: event.target.value as Term["kind"] })}>
          <option value="term">译名 / 术语</option>
          <option value="asr_fix">识别纠错</option>
        </select>
        <select className="field" value={draft.scope} onChange={(event) => setDraft({ ...draft, scope: event.target.value as Term["scope"] })}>
          <option value="shared">所有项目通用</option>
          <option value="project">只用于这个项目</option>
        </select>
        <button className="btn primary" disabled={!draft.source.trim() || !draft.target.trim()} onClick={() => save(draft)}>
          <Plus /> 添加
        </button>
        <span className="grow" />
        <button className="btn ghost" onClick={importFile} title="导入旧版词典或两列文本">
          <Upload /> 导入
        </button>
      </div>
      {pending && (
        <div className="notice" style={{ marginTop: 0, marginBottom: 10 }}>
          <div className="items">有 {pending.ids.length} 句包含“{pending.word}”。要按新的词条重新翻译这些句子吗？</div>
          <button className="btn primary" onClick={() => (void useApp.getState().run("translate", { cue_ids: pending.ids }), setPending(null))}>
            重新翻译这 {pending.ids.length} 句
          </button>
          <button className="btn ghost" onClick={() => setPending(null)}>
            不用
          </button>
        </div>
      )}
      {candidates.length > 0 && (
        <div className="candidates">
          <h3 style={{ marginTop: 0 }}>像是名字的词，还没有固定译法（{candidates.length}）</h3>
          <div className="muted" style={{ fontSize: 12, marginBottom: 6 }}>
            这类词最容易前后译得不一样。点词可以跳到它出现的地方；填上译名按回车，包含它的句子可以一键重译。
          </div>
          {candidates.slice(0, allCandidates ? candidates.length : 8).map((candidate) => (
            <div key={candidate.word} className="candidate">
              <div className="row" style={{ gap: 6 }}>
                <button className="btn ghost word" title="跳到它出现的地方（再点看下一处）" onClick={() => visit(candidate.word, candidate.cues)}>
                  {candidate.word}
                </button>
                <span className="muted" style={{ fontSize: 12 }}>
                  {candidate.count} 处
                </span>
                <input
                  className="field grow"
                  placeholder="固定译法"
                  value={names[candidate.word] ?? ""}
                  onChange={(event) => setNames({ ...names, [candidate.word]: event.target.value })}
                  onKeyDown={(event) =>
                    event.key === "Enter" && (names[candidate.word] ?? "").trim() && void save({ source: candidate.word, target: names[candidate.word], kind: "term", scope: draft.scope }, false)
                  }
                />
              </div>
              {candidate.like && (
                <div className="row" style={{ gap: 6, marginTop: 3 }}>
                  <span className="muted" style={{ fontSize: 12 }}>
                    和“{candidate.like}”只差一点，可能是同一个词听错了
                  </span>
                  <button className="btn" onClick={() => save({ source: candidate.word, target: candidate.like, kind: "asr_fix", scope: "project" }, false)}>
                    改成“{candidate.like}”
                  </button>
                </div>
              )}
            </div>
          ))}
          {candidates.length > 8 && (
            <button className="btn ghost" onClick={() => setAllCandidates(!allCandidates)}>
              {allCandidates ? "收起" : `显示全部 ${candidates.length} 个`}
            </button>
          )}
        </div>
      )}
      <input className="field" style={{ width: "100%", marginBottom: 6 }} placeholder={`在 ${terms.length} 条里查找`} value={query} onChange={(event) => setQuery(event.target.value)} />
      {shown.slice(0, 400).map((term) => (
        <div key={term.id} className="term-row" title={term.note}>
          <span className="t">{term.source}</span>
          <span className="muted">→</span>
          <span className="t">{term.target}</span>
          <span className="row" style={{ gap: 4 }}>
            {term.kind === "asr_fix" && <span className="chip">纠错</span>}
            {term.scope === "project" && <span className="chip">本项目</span>}
            <button className="btn ghost icon danger" title="删除这一条" onClick={() => remove(term)}>
              <Trash2 />
            </button>
          </span>
        </div>
      ))}
    </>
  );
}

// --------------------------------------------------------------------------- style

function StylePanel() {
  const project = useApp((state) => state.project)!;
  const fonts = useApp((state) => state.app!.fonts);
  const style = project.style;
  const update = (patch: Partial<Style>) => void useApp.getState().patchProject({ style: patch });
  return (
    <>
      <div className="muted" style={{ marginBottom: 10 }}>改动会立刻出现在上面的预览里，导出的成片和预览一致。</div>
      <div className="form-row">
        <label>字体</label>
        <select className="field" value={style.font} onChange={(event) => update({ font: event.target.value })}>
          {fonts.map((font) => (
            <option key={font.name} value={font.name}>
              {font.label}
            </option>
          ))}
        </select>
      </div>
      <div className="form-row">
        <label>字号 {style.size}</label>
        <input type="range" min={30} max={110} value={style.size} onChange={(event) => update({ size: Number(event.target.value) })} />
      </div>
      <div className="form-row">
        <label>颜色</label>
        <div className="row">
          <input type="color" value={style.color} onChange={(event) => update({ color: event.target.value })} />
          <span className="muted">描边</span>
          <input type="color" value={style.outline_color} onChange={(event) => update({ outline_color: event.target.value })} />
          <label className="row" style={{ gap: 4, marginLeft: 8 }}>
            <input type="checkbox" checked={style.bold} onChange={(event) => update({ bold: event.target.checked })} /> 加粗
          </label>
        </div>
      </div>
      <div className="form-row">
        <label>描边 {style.outline}</label>
        <input type="range" min={0} max={8} step={0.5} value={style.outline} onChange={(event) => update({ outline: Number(event.target.value) })} />
      </div>
      <div className="form-row">
        <label>离底边 {style.margin_v}</label>
        <input type="range" min={10} max={300} value={style.margin_v} onChange={(event) => update({ margin_v: Number(event.target.value) })} />
      </div>
      <div className="form-row">
        <label title="画面里已经有字幕时，用一条色带盖住它，译文字幕显示在色带上">遮住底部 {style.cover ? `${style.cover}%` : "不遮"}</label>
        <div className="row">
          <input type="range" min={0} max={40} value={style.cover ?? 0} onChange={(event) => update({ cover: Number(event.target.value) })} />
          <input type="color" title="色带颜色" value={style.cover_color ?? "#101010"} onChange={(event) => update({ cover_color: event.target.value })} />
        </div>
      </div>
      <div className="form-row">
        <label>每行字数 {style.max_chars}</label>
        <input type="range" min={12} max={34} value={style.max_chars} onChange={(event) => update({ max_chars: Number(event.target.value) })} />
      </div>
      <div className="form-row">
        <label>显示原文</label>
        <select className="field" value={style.bilingual} onChange={(event) => update({ bilingual: event.target.value as Style["bilingual"] })}>
          <option value="none">只显示译文</option>
          <option value="below">译文在上，原文在下</option>
          <option value="above">原文在上，译文在下</option>
        </select>
      </div>
      {style.bilingual !== "none" && (
        <div className="form-row">
          <label>原文大小</label>
          <input type="range" min={0.4} max={1} step={0.02} value={style.source_scale} onChange={(event) => update({ source_scale: Number(event.target.value) })} />
        </div>
      )}
    </>
  );
}

// --------------------------------------------------------------------------- the project's own settings

function ProjectPanel() {
  const project = useApp((state) => state.project)!;
  const [notes, setNotes] = useState(project.notes);
  const media = project.media;
  const reveal = (path: string) => void api("/reveal", "POST", { path }).catch((error) => useApp.getState().toast(error.message, "error"));
  const importSubtitles = async (role: "source" | "target") => {
    const { path } = await api<{ path: string }>("/dialog", "POST", { kind: "subtitle", title: role === "source" ? "选择原文字幕（日文）" : "选择译文字幕（中文）" });
    if (!path) return;
    try {
      useApp.getState().applyChange(await api(`/projects/${project.id}/import-subtitles`, "POST", { path, role }));
      useApp.getState().toast("字幕已导入，可以撤销。", "ok");
    } catch (error) {
      useApp.getState().toast((error as Error).message, "error");
    }
  };
  const relocate = async () => {
    const { path } = await api<{ path: string }>("/dialog", "POST", { kind: "video", title: "原视频现在在哪里" });
    if (path) await useApp.getState().patchProject({ source_path: path });
  };
  return (
    <>
      <h3>背景说明（翻译时给模型看）</h3>
      <textarea
        className="field"
        style={{ width: "100%" }}
        rows={4}
        placeholder="例如：这是赛马娘的同人广播剧，说话的是目白阿尔丹和她的训练员，语气礼貌。"
        value={notes}
        onChange={(event) => setNotes(event.target.value)}
        onBlur={() => notes !== project.notes && void useApp.getState().patchProject({ notes })}
      />
      <div className="muted" style={{ fontSize: 12 }}>在线翻译接口会用到；本机 Sakura 模型不读这段说明。</div>

      <h3>原视频</h3>
      <div style={{ userSelect: "text", wordBreak: "break-all" }}>{media?.path || project.source.url || "（还在下载）"}</div>
      {media && (
        <div className="muted" style={{ fontSize: 12, margin: "2px 0 6px" }}>
          {media.video ? `${media.video.display_width}×${media.video.display_height} · ${media.video.codec} · ${media.video.fps.toFixed(2)} 帧/秒 · ` : "只有声音 · "}
          {clock(media.duration_ms, false)}
        </div>
      )}
      <div className="row">
        <button className="btn" onClick={relocate}>
          原视频换了位置…
        </button>
        <button className="btn" onClick={() => reveal(project.dir)}>
          <FolderOpen /> 打开项目文件夹
        </button>
      </div>
      {media && media.audio.length > 1 && (
        <>
          <h3>用哪条音轨识别</h3>
          <select className="field" style={{ width: "100%" }} value={project.audio_index ?? ""} onChange={(event) => useApp.getState().patchProject({ audio_index: Number(event.target.value) })}>
            {media.audio.map((track, number) => (
              <option key={track.index} value={track.index}>
                第 {number + 1} 条 · {track.language || "未标注语言"} {track.title} · {track.codec} {track.channels} 声道
              </option>
            ))}
          </select>
          <div className="muted" style={{ fontSize: 12 }}>换音轨后，点上方的“继续自动处理”重新识别。</div>
        </>
      )}
      <h3>已有字幕</h3>
      <div className="row">
        <button className="btn" onClick={() => importSubtitles("source")}>
          导入原文字幕…
        </button>
        <button className="btn" onClick={() => importSubtitles("target")}>
          导入译文字幕…
        </button>
      </div>
      <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>支持 SRT、ASS、VTT。旧版任务里的 source.ja.srt 和 machine.zh.srt 可以这样带过来。</div>
    </>
  );
}
