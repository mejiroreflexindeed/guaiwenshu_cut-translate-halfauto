// One store for what the window shows. The service is the source of truth: every edit is sent there and the
// answer (also broadcast as an event) is what updates this state, so two windows on one project stay in step.

import { create } from "zustand";
import { api, AppInfo, Candidate, ChangeEvent, Cue, CueOp, Issue, IssueSummary, Job, Project, Term } from "./api";

export type Filter = "all" | "issues" | "untranslated";
export type Panel = "issues" | "terms" | "style" | "project";

interface Toast {
  id: number;
  kind: "info" | "error" | "ok";
  text: string;
}

interface State {
  app: AppInfo | null;
  project: Project | null;
  cues: Cue[];
  issues: Record<string, Issue[]>;
  issueSummary: IssueSummary;
  terms: Term[];
  candidates: Candidate[];
  jobs: Record<string, Job>;
  models: { asr: boolean; llm: boolean };
  selection: string[];
  anchor: string | null;
  editing: { id: string; field: "source" | "target" } | null;
  filter: Filter;
  search: string;
  panel: Panel;
  dialog: "settings" | "export" | "shortcuts" | null;
  toasts: Toast[];
  loadApp: () => Promise<void>;
  openProject: (id: string) => Promise<void>;
  showProject: (full: any) => void;
  loadCandidates: () => void;
  closeProject: () => void;
  onEvent: (message: any) => void;
  applyChange: (change: ChangeEvent) => void;
  ops: (label: string, ops: CueOp[]) => Promise<void>;
  undo: () => Promise<void>;
  redo: () => Promise<void>;
  run: (kind: string, body?: Record<string, unknown>) => Promise<any>;
  cancelJob: (id: string) => Promise<void>;
  select: (id: string | null, mode?: "single" | "toggle" | "range") => void;
  selectMany: (ids: string[]) => void;
  setEditing: (editing: State["editing"]) => void;
  set: (partial: Partial<State>) => void;
  toast: (text: string, kind?: Toast["kind"]) => void;
  dismissToast: (id: number) => void;
  patchProject: (body: Record<string, unknown>) => Promise<void>;
}

const emptySummary: IssueSummary = { error: 0, warn: 0, info: 0, cues: 0 };
const byTime = (a: Cue, b: Cue) => a.start - b.start || a.end - b.end || (a.id < b.id ? -1 : 1);
let toastId = 0;
let candidateTimer = 0;

export const useApp = create<State>((set, get) => ({
  app: null,
  project: null,
  cues: [],
  issues: {},
  issueSummary: emptySummary,
  terms: [],
  candidates: [],
  jobs: {},
  models: { asr: false, llm: false },
  selection: [],
  anchor: null,
  editing: null,
  filter: "all",
  search: "",
  panel: "issues",
  dialog: null,
  toasts: [],

  set: (partial) => set(partial),

  toast: (text, kind = "info") => {
    const id = ++toastId;
    set({ toasts: [...get().toasts, { id, kind, text }] });
    window.setTimeout(() => get().dismissToast(id), kind === "error" ? 9000 : 4500);
  },
  dismissToast: (id) => set({ toasts: get().toasts.filter((toast) => toast.id !== id) }),

  loadApp: async () => {
    const app = await api<AppInfo>("/app");
    const jobs = { ...get().jobs };
    for (const job of app.jobs) jobs[job.id] = job;
    set({ app, jobs, models: app.models });
  },

  showProject: (full) => {
    const jobs = { ...get().jobs };
    for (const job of full.jobs as Job[]) if (!jobs[job.id] || jobs[job.id].status === "queued" || jobs[job.id].status === "running") jobs[job.id] = job;
    set({
      project: full.project,
      cues: full.cues,
      issues: full.issues,
      issueSummary: full.issue_summary,
      terms: full.terms,
      candidates: [],
      jobs,
      selection: [],
      anchor: null,
      editing: null,
      filter: "all",
      search: "",
    });
    get().loadCandidates();
  },

  // Names without a fixed translation are looked for a moment after the text last changed, not on every keystroke.
  loadCandidates: () => {
    window.clearTimeout(candidateTimer);
    candidateTimer = window.setTimeout(async () => {
      const project = get().project;
      if (!project) return;
      try {
        const result = await api<{ candidates: Candidate[] }>(`/projects/${project.id}/terms/candidates`);
        if (get().project?.id === project.id) set({ candidates: result.candidates });
      } catch {
        /* a suggestion list: nothing to report when it cannot be made */
      }
    }, 600);
  },

  openProject: async (id) => {
    try {
      get().showProject(await api(`/projects/${id}`));
    } catch (error) {
      get().toast((error as Error).message, "error");
      await get().loadApp();
    }
  },

  closeProject: () => {
    set({ project: null, cues: [], issues: {}, issueSummary: emptySummary, candidates: [], selection: [], editing: null });
    void get().loadApp();
  },

  applyChange: (change) => {
    const state = get();
    if (!state.project || change.project !== state.project.id) return;
    let cues = state.cues;
    if (change.upsert.length || change.remove.length) {
      const gone = new Set(change.remove);
      const fresh = new Map(change.upsert.map((cue) => [cue.id, cue]));
      cues = cues.filter((cue) => !gone.has(cue.id) && !fresh.has(cue.id)).concat(change.upsert);
      cues.sort(byTime);
      state.loadCandidates();
    }
    const alive = new Set(cues.map((cue) => cue.id));
    set({
      cues,
      issues: change.issues,
      issueSummary: change.issue_summary,
      selection: state.selection.filter((id) => alive.has(id)),
      project: { ...state.project, rev: Math.max(state.project.rev, change.rev), history: change.history, cue_count: cues.length, translated_count: cues.filter((cue) => cue.target).length },
    });
  },

  onEvent: (message) => {
    const state = get();
    if (message.type === "job") {
      const job = message.job as Job;
      const before = state.jobs[job.id];
      set({ jobs: { ...state.jobs, [job.id]: job } });
      if (before?.status !== job.status && job.project === state.project?.id) {
        if (job.status === "error") state.toast(`${job.title}没有完成：${job.error}`, "error");
        if (job.status === "done" && job.result?.note) state.toast(job.result.note);
        if (job.status === "done" && job.kind === "export") state.toast(`已导出：${job.result?.file ?? ""}`, "ok");
        if (job.status === "done" && job.result?.skipped && typeof job.result.skipped === "string") state.toast(job.result.skipped);
      }
    } else if (message.type === "cues") {
      state.applyChange(message as ChangeEvent);
    } else if (message.type === "project" && state.project && message.project.id === state.project.id) {
      set({ project: { ...message.project, history: state.project.history } });
    } else if (message.type === "models") {
      set({ models: message.models });
    } else if (message.type === "hello") {
      const jobs = { ...state.jobs };
      for (const job of message.jobs as Job[]) jobs[job.id] = job;
      set({ jobs });
    }
  },

  ops: async (label, ops) => {
    const project = get().project;
    if (!project || !ops.length) return;
    try {
      get().applyChange(await api<ChangeEvent>(`/projects/${project.id}/ops`, "POST", { label, ops }));
    } catch (error) {
      get().toast((error as Error).message, "error");
    }
  },

  undo: async () => {
    const project = get().project;
    if (!project?.history.undo) return;
    const change = await api<any>(`/projects/${project.id}/undo`, "POST");
    if (!change.nothing) {
      get().applyChange(change);
      get().toast(`已撤销：${project.history.undo}`);
    }
  },

  redo: async () => {
    const project = get().project;
    if (!project?.history.redo) return;
    const change = await api<any>(`/projects/${project.id}/redo`, "POST");
    if (!change.nothing) {
      get().applyChange(change);
      get().toast(`已重做：${project.history.redo}`);
    }
  },

  run: async (kind, body = {}) => {
    const project = get().project;
    if (!project) return null;
    try {
      const result = await api<any>(`/projects/${project.id}/run`, "POST", { kind, ...body });
      // a quick job may already have finished (its events arrive first): never put this older snapshot over newer news
      if (result.job && !get().jobs[result.job.id]) set({ jobs: { ...get().jobs, [result.job.id]: result.job } });
      return result;
    } catch (error) {
      get().toast((error as Error).message, "error");
      return null;
    }
  },

  cancelJob: async (id) => {
    await api(`/jobs/${id}/cancel`, "POST");
  },

  select: (id, mode = "single") => {
    const state = get();
    if (id === null) return set({ selection: [], anchor: null });
    if (mode === "toggle") {
      const has = state.selection.includes(id);
      return set({ selection: has ? state.selection.filter((item) => item !== id) : [...state.selection, id], anchor: id });
    }
    if (mode === "range" && state.anchor) {
      const ids = state.cues.map((cue) => cue.id);
      const from = ids.indexOf(state.anchor);
      const to = ids.indexOf(id);
      if (from >= 0 && to >= 0) return set({ selection: ids.slice(Math.min(from, to), Math.max(from, to) + 1) });
    }
    set({ selection: [id], anchor: id });
  },
  selectMany: (ids) => set({ selection: ids, anchor: ids[0] ?? null }),
  setEditing: (editing) => set({ editing }),

  patchProject: async (body) => {
    const project = get().project;
    if (!project) return;
    try {
      const result = await api<any>(`/projects/${project.id}`, "PATCH", body);
      set({ project: { ...result.project, history: get().project?.history ?? result.project.history }, issues: result.issues, issueSummary: result.issue_summary });
    } catch (error) {
      get().toast((error as Error).message, "error");
    }
  },
}));

/** Jobs of the open project that are still going, oldest first. */
export function activeJobs(jobs: Record<string, Job>, projectId: string | undefined): Job[] {
  return Object.values(jobs)
    .filter((job) => job.project === projectId && (job.status === "queued" || job.status === "running"))
    .sort((a, b) => a.created - b.created);
}

export function worstSeverity(issues: Issue[] | undefined): "error" | "warn" | "info" | null {
  if (!issues?.length) return null;
  if (issues.some((issue) => issue.severity === "error")) return "error";
  return issues.some((issue) => issue.severity === "warn") ? "warn" : "info";
}
