// The subtitle table: original and translation side by side, edited in place, in step with the video.

import { useVirtualizer } from "@tanstack/react-virtual";
import { Combine, Languages, Mic, Play, Plus, Scissors, Search, Trash2 } from "lucide-react";
import { memo, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { Cue, Issue } from "../api";
import { deleteSelected, insertAtPlayhead, mergeSelected, playSelected, rerecogniseSelected, retranslateSelected, splitAtPlayhead } from "../lib/actions";
import { clock, cueIndexAt, parseClock, player } from "../lib/player";
import { Filter, useApp, worstSeverity } from "../store";

function useActiveCueId(cues: Cue[]): string | null {
  return useSyncExternalStore(player.onCoarse, () => {
    const index = cueIndexAt(cues, player.time);
    return index >= 0 ? cues[index].id : null;
  });
}

export function CueList() {
  const cues = useApp((state) => state.cues);
  const issues = useApp((state) => state.issues);
  const selection = useApp((state) => state.selection);
  const editing = useApp((state) => state.editing);
  const filter = useApp((state) => state.filter);
  const search = useApp((state) => state.search);
  const summary = useApp((state) => state.issueSummary);
  const scroller = useRef<HTMLDivElement>(null);
  const activeId = useActiveCueId(cues);
  const untranslated = useMemo(() => cues.filter((cue) => cue.source.trim() && !cue.target.trim()).length, [cues]);

  const rows = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return cues
      .map((cue, index) => ({ cue, index }))
      .filter(({ cue }) => (filter === "issues" ? issues[cue.id]?.length : filter === "untranslated" ? cue.source.trim() && !cue.target.trim() : true))
      .filter(({ cue }) => !needle || cue.source.toLowerCase().includes(needle) || cue.target.toLowerCase().includes(needle));
  }, [cues, issues, filter, search]);

  const virtual = useVirtualizer({ count: rows.length, getScrollElement: () => scroller.current, estimateSize: () => 49, overscan: 10, getItemKey: (index) => rows[index].cue.id });
  const chosen = useMemo(() => new Set(selection), [selection]);

  // keep the selected cue, or while playing the spoken one, in view
  const lastScrolled = useRef<string | null>(null);
  useEffect(() => {
    const wanted = selection.length === 1 ? selection[0] : player.playing && !editing ? activeId : null;
    if (!wanted || wanted === lastScrolled.current) return;
    lastScrolled.current = wanted;
    const index = rows.findIndex((row) => row.cue.id === wanted);
    if (index >= 0) virtual.scrollToIndex(index, { align: "auto" });
  }, [selection, activeId, rows, editing]);

  const setFilter = (value: Filter) => useApp.getState().set({ filter: value });
  return (
    <div className="cues">
      <div className="toolbar">
        <div className="seg">
          <button className={filter === "all" ? "on" : ""} onClick={() => setFilter("all")}>
            全部 <span className="badge">{cues.length}</span>
          </button>
          <button className={filter === "issues" ? "on" : ""} onClick={() => setFilter("issues")}>
            需要看看 <span className={`badge ${summary.error ? "error" : summary.cues ? "warn" : ""}`}>{summary.cues}</span>
          </button>
          <button className={filter === "untranslated" ? "on" : ""} onClick={() => setFilter("untranslated")}>
            未翻译 <span className="badge">{untranslated}</span>
          </button>
        </div>
        <div className="row grow" style={{ marginLeft: 6, gap: 4 }}>
          <Search size={14} className="muted" />
          <input id="cue-search" className="field grow" style={{ maxWidth: 220 }} placeholder="搜索原文或译文" value={search} onChange={(event) => useApp.getState().set({ search: event.target.value })} />
        </div>
        <button className="btn ghost" title="在播放位置新建一条字幕（N）" onClick={insertAtPlayhead}>
          <Plus /> 新建
        </button>
        <button className="btn ghost" title="在播放位置把字幕拆成两条（S）" onClick={splitAtPlayhead}>
          <Scissors /> 拆分
        </button>
        <button className="btn ghost" title="合并选中的字幕（M）" onClick={mergeSelected}>
          <Combine /> 合并
        </button>
      </div>
      <div className="cue-head">
        <div style={{ textAlign: "right" }}>#</div>
        <div>时间</div>
        <div>原文</div>
        <div>译文</div>
        <div />
      </div>
      <div className="cue-scroll" ref={scroller}>
        {rows.length === 0 && <div className="empty">{cues.length ? "没有符合条件的字幕。" : "还没有字幕。自动处理开始后，识别出的句子会陆续出现在这里。"}</div>}
        <div style={{ height: virtual.getTotalSize(), position: "relative" }}>
          {virtual.getVirtualItems().map((item) => {
            const { cue, index } = rows[item.index];
            return (
              <div key={cue.id} data-index={item.index} ref={virtual.measureElement} style={{ position: "absolute", top: 0, left: 0, right: 0, transform: `translateY(${item.start}px)` }}>
                <Row cue={cue} number={index + 1} selected={chosen.has(cue.id)} active={cue.id === activeId} issues={issues[cue.id]} editing={editing?.id === cue.id ? editing.field : null} />
              </div>
            );
          })}
        </div>
      </div>
      {selection.length > 0 && !editing && (
          <div className="selbar">
            <span className="count">已选 {selection.length} 条</span>
            <button className="btn ghost" title="只播放选中的部分（Ctrl+空格）" onClick={playSelected}>
              <Play /> 听
            </button>
            <button className="btn ghost" title="只重新翻译选中的句子（Ctrl+R）" onClick={retranslateSelected}>
              <Languages /> 重新翻译
            </button>
            <button className="btn ghost" title="重新听这一段并识别（Ctrl+Shift+R）" onClick={rerecogniseSelected}>
              <Mic /> 重新识别
            </button>
            <button className="btn ghost danger" title="删除（Delete）" onClick={deleteSelected}>
              <Trash2 />
            </button>
          </div>
      )}
    </div>
  );
}

interface RowProps {
  cue: Cue;
  number: number;
  selected: boolean;
  active: boolean;
  issues: Issue[] | undefined;
  editing: "source" | "target" | null;
}

const Row = memo(function Row({ cue, number, selected, active, issues, editing }: RowProps) {
  const [timeField, setTimeField] = useState<"start" | "end" | null>(null);
  const severity = worstSeverity(issues);
  const duration = cue.end - cue.start;
  const stale = issues?.some((issue) => issue.rule === "stale");

  const click = (event: React.MouseEvent) => {
    const state = useApp.getState();
    if (event.shiftKey) return state.select(cue.id, "range");
    if (event.ctrlKey || event.metaKey) return state.select(cue.id, "toggle");
    state.select(cue.id);
    if (!state.editing) player.seekToCue(cue);
  };
  const edit = (field: "source" | "target") => (event: React.MouseEvent) => {
    event.stopPropagation();
    const state = useApp.getState();
    state.selectMany([cue.id]);
    state.setEditing({ id: cue.id, field });
    player.seekToCue(cue);
  };
  const commitTime = (field: "start" | "end", text: string) => {
    setTimeField(null);
    const value = parseClock(text);
    if (value === null || value === cue[field]) return;
    void useApp.getState().ops("修改时间", [{ op: "set", id: cue.id, fields: { [field]: value } }]);
  };

  return (
    <div className={`cue ${selected ? "sel" : ""} ${active ? "now" : ""}`} onClick={click}>
      <div className="num">{number}</div>
      <div className="times" title="双击可以直接输入时间">
        {(["start", "end"] as const).map((field) =>
          timeField === field ? (
            <input
              key={field}
              className="time-edit"
              autoFocus
              defaultValue={clock(cue[field])}
              onClick={(event) => event.stopPropagation()}
              onBlur={(event) => commitTime(field, event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter") commitTime(field, event.currentTarget.value);
                if (event.key === "Escape") setTimeField(null);
                event.stopPropagation();
              }}
            />
          ) : (
            <div key={field} onDoubleClick={(event) => (event.stopPropagation(), setTimeField(field))}>
              {clock(cue[field])}
              {field === "end" && <span className={`dur ${duration < 500 || duration > 8000 ? "bad" : ""}`}> {(duration / 1000).toFixed(1)}s</span>}
            </div>
          ),
        )}
      </div>
      {editing === "source" ? <Editor cue={cue} field="source" /> : <div className={`text src ${cue.source ? "" : "empty-text"}`} onDoubleClick={edit("source")}>{cue.source || "（没有原文）"}</div>}
      {editing === "target" ? (
        <Editor cue={cue} field="target" />
      ) : (
        <div className={`text ${cue.target ? "" : "empty-text"} ${stale ? "stale" : ""}`} onClick={selected ? edit("target") : undefined} onDoubleClick={edit("target")}>
          {cue.target || (cue.source ? "（还没有译文）" : "")}
        </div>
      )}
      <div className="flag" title={issues?.map((issue) => `${issue.label}：${issue.message}`).join("\n")}>
        {severity && (
          <span
            className={`dot ${severity}`}
            onClick={(event) => {
              event.stopPropagation();
              useApp.getState().selectMany([cue.id]);
              useApp.getState().set({ panel: "issues" });
            }}
          />
        )}
      </div>
    </div>
  );
});

function Editor({ cue, field }: { cue: Cue; field: "source" | "target" }) {
  const ref = useRef<HTMLTextAreaElement>(null);
  const [value, setValue] = useState(cue[field]);
  const done = useRef(false);

  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    element.focus();
    element.setSelectionRange(element.value.length, element.value.length);
  }, []);
  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    element.style.height = "auto";
    element.style.height = element.scrollHeight + "px";
  }, [value]);

  const finish = (save: boolean, next?: { step?: 1 | -1; field?: "source" | "target" }) => {
    if (done.current) return;
    done.current = true;
    const state = useApp.getState();
    if (save && value.trim() !== cue[field].trim()) void state.ops(field === "target" ? "修改译文" : "修改原文", [{ op: "set", id: cue.id, fields: { [field]: value } }]);
    if (next?.field) return state.setEditing({ id: cue.id, field: next.field });
    if (next?.step) {
      const index = state.cues.findIndex((item) => item.id === cue.id);
      const other = state.cues[index + next.step];
      if (other) {
        state.selectMany([other.id]);
        state.setEditing({ id: other.id, field });
        player.seekToCue(other);
        return;
      }
    }
    state.setEditing(null);
  };

  return (
    <textarea
      ref={ref}
      value={value}
      rows={1}
      onChange={(event) => setValue(event.target.value)}
      onClick={(event) => event.stopPropagation()}
      onBlur={() => finish(true)}
      onKeyDown={(event) => {
        event.stopPropagation();
        if (event.key === "Escape") finish(false);
        else if (event.key === "Enter" && !event.shiftKey) (event.preventDefault(), finish(true, { step: 1 }));
        else if (event.key === "Tab") (event.preventDefault(), finish(true, { field: field === "target" ? "source" : "target" }));
        else if (event.altKey && (event.key === "ArrowDown" || event.key === "ArrowUp")) (event.preventDefault(), finish(true, { step: event.key === "ArrowDown" ? 1 : -1 }));
        else if (event.ctrlKey && event.key === " ") (event.preventDefault(), player.playRange(cue.start, cue.end));
      }}
    />
  );
}
