// Editing commands, shared by the toolbar, the timeline, the context actions and the keyboard.

import { Cue, CueOp } from "../api";
import { useApp } from "../store";
import { cueIndexAt, player } from "./player";

const BREAKS = "、。！？，,.!?；;… 　";

function selectedCues(): Cue[] {
  const { cues, selection } = useApp.getState();
  const chosen = new Set(selection);
  return cues.filter((cue) => chosen.has(cue.id));
}

/** Where to cut a text when a cue is split at `ratio` of its duration: the nearest punctuation, else the proportional spot. */
function cutPoint(text: string, ratio: number): number {
  if (!text) return 0;
  const goal = Math.round(text.length * ratio);
  let best = -1;
  for (let index = 1; index < text.length; index++) {
    if (BREAKS.includes(text[index - 1]) && (best < 0 || Math.abs(index - goal) < Math.abs(best - goal))) best = index;
  }
  return best > 0 && Math.abs(best - goal) <= Math.max(3, text.length * 0.35) ? best : Math.max(1, Math.min(text.length - 1, goal));
}

export function splitAtPlayhead(): void {
  const { cues, selection, ops, toast, selectMany } = useApp.getState();
  const time = Math.round(player.time / 10) * 10;
  const selected = cues.find((cue) => selection.length === 1 && cue.id === selection[0] && cue.start < time && cue.end > time);
  const target = selected ?? cues[cueIndexAt(cues, time)];
  if (!target || time - target.start < 150 || target.end - time < 150) {
    toast("把播放位置放到要拆开的那条字幕中间，再拆分。");
    return;
  }
  const ratio = (time - target.start) / (target.end - target.start);
  const sourceCut = cutPoint(target.source, ratio);
  const targetCut = cutPoint(target.target, ratio);
  const second = { ...target, id: undefined, start: time + 40, source: target.source.slice(sourceCut).trim(), target: target.target.slice(targetCut).trim(), target_of: "" };
  void ops("拆分字幕", [
    { op: "set", id: target.id, fields: { end: time, source: target.source.slice(0, sourceCut).trim(), target: target.target.slice(0, targetCut).trim(), target_of: "" } },
    { op: "add", cue: second as Partial<Cue> },
  ]).then(() => selectMany([target.id]));
}

export function mergeSelected(): void {
  const { cues, ops, toast, selectMany } = useApp.getState();
  let chosen = selectedCues();
  if (chosen.length === 1) {
    const index = cues.findIndex((cue) => cue.id === chosen[0].id);
    if (cues[index + 1]) chosen = [chosen[0], cues[index + 1]];
  }
  if (chosen.length < 2) {
    toast("选中两条以上相邻的字幕再合并（选中一条时会和下一条合并）。");
    return;
  }
  const first = chosen[0];
  const spaced = /[A-Za-z]$/.test(first.source) ? " " : "";
  const list: CueOp[] = chosen.slice(1).map((cue) => ({ op: "del", id: cue.id }));
  list.push({
    op: "set",
    id: first.id,
    fields: {
      end: Math.max(...chosen.map((cue) => cue.end)),
      source: chosen.map((cue) => cue.source).filter(Boolean).join(spaced),
      target: chosen.map((cue) => cue.target).filter(Boolean).join(chosen.some((cue) => cue.target.includes("\n")) ? "\n" : " "),
      target_of: "",
    },
  });
  void ops(`合并 ${chosen.length} 条字幕`, list).then(() => selectMany([first.id]));
}

export function deleteSelected(): void {
  const { ops, selection } = useApp.getState();
  if (!selection.length) return;
  void ops(`删除 ${selection.length} 条字幕`, selection.map((id) => ({ op: "del", id })));
}

export function insertAtPlayhead(): void {
  const { cues, ops, selectMany, set } = useApp.getState();
  const start = Math.round(player.time / 10) * 10;
  const following = cues.find((cue) => cue.start > start);
  const end = Math.min(start + 2000, following ? following.start - 40 : start + 2000);
  if (end - start < 200 || cueIndexAt(cues, start) >= 0) {
    useApp.getState().toast("这里已经有字幕了。把播放位置移到空白处再新建。");
    return;
  }
  const before = new Set(cues.map((cue) => cue.id));
  void ops("新建字幕", [{ op: "add", cue: { start, end, source: "", target: "" } }]).then(() => {
    const created = useApp.getState().cues.find((cue) => !before.has(cue.id));
    if (created) {
      selectMany([created.id]);
      set({ editing: { id: created.id, field: "target" } });
    }
  });
}

/** Move the start or end of the selected cues by `delta` ms, staying clear of the neighbours. */
export function nudge(edge: "start" | "end" | "both", delta: number): void {
  const { cues, ops } = useApp.getState();
  const chosen = selectedCues();
  if (!chosen.length) return;
  const list: CueOp[] = chosen.map((cue) => {
    const index = cues.findIndex((item) => item.id === cue.id);
    const floor = edge === "end" ? cue.start + 100 : cues[index - 1] && !chosen.includes(cues[index - 1]) ? cues[index - 1].end : 0;
    const ceiling = cues[index + 1] && !chosen.includes(cues[index + 1]) ? cues[index + 1].start : Infinity;
    const fields: Partial<Cue> = {};
    if (edge !== "end") fields.start = Math.max(floor, Math.min(edge === "start" ? cue.end - 100 : ceiling, cue.start + delta));
    if (edge !== "start") fields.end = Math.max(cue.start + 100, Math.min(ceiling, cue.end + delta));
    if (edge === "both") fields.end = fields.start! + (cue.end - cue.start);
    return { op: "set", id: cue.id, fields };
  });
  void ops("调整时间", list);
}

export function edgeToPlayhead(edge: "start" | "end"): void {
  const chosen = selectedCues();
  if (chosen.length !== 1) return;
  const time = Math.round(player.time / 10) * 10;
  const cue = chosen[0];
  if (edge === "start" && time < cue.end - 100) void useApp.getState().ops("起点设到播放位置", [{ op: "set", id: cue.id, fields: { start: time } }]);
  if (edge === "end" && time > cue.start + 100) void useApp.getState().ops("终点设到播放位置", [{ op: "set", id: cue.id, fields: { end: time } }]);
}

export function goToCue(cue: Cue, options: { play?: boolean; edit?: "source" | "target" } = {}): void {
  const state = useApp.getState();
  state.selectMany([cue.id]);
  if (options.edit) state.set({ editing: { id: cue.id, field: options.edit } });
  if (options.play) player.playRange(cue.start, cue.end);
  else player.seekToCue(cue);
}

export function stepCue(direction: 1 | -1): void {
  const { cues, selection } = useApp.getState();
  if (!cues.length) return;
  const current = selection.length ? cues.findIndex((cue) => cue.id === selection[selection.length - 1]) : cueIndexAt(cues, player.time);
  const next = cues[Math.max(0, Math.min(cues.length - 1, current + direction))];
  if (next) goToCue(next);
}

export function stepIssue(direction: 1 | -1): void {
  const { cues, issues, selection, toast } = useApp.getState();
  const flagged = cues.filter((cue) => issues[cue.id]?.length);
  if (!flagged.length) {
    toast("没有需要看的问题了。", "ok");
    return;
  }
  const here = selection.length ? cues.findIndex((cue) => cue.id === selection[0]) : cueIndexAt(cues, player.time);
  const order = direction > 0 ? cues.slice(here + 1).concat(cues.slice(0, here + 1)) : cues.slice(0, Math.max(0, here)).reverse().concat(cues.slice(Math.max(0, here)).reverse());
  const next = order.find((cue) => issues[cue.id]?.length);
  if (next) goToCue(next);
}

export function retranslateSelected(): void {
  const { selection, run, toast } = useApp.getState();
  if (!selection.length) return toast("先选中要重新翻译的字幕。");
  void run("translate", { cue_ids: selection });
}

export function rerecogniseSelected(): void {
  const { selection, run, toast } = useApp.getState();
  if (!selection.length) return toast("先选中要重新识别的字幕（没有字幕的地方可以先按 N 新建一条）。");
  void run("recognise", { cue_ids: selection });
}

export function playSelected(): void {
  const chosen = selectedCues();
  if (chosen.length) player.playRange(chosen[0].start, chosen[chosen.length - 1].end);
  else player.toggle();
}
