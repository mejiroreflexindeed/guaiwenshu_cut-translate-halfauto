// Types shared with the local service, and the two ways of talking to it: requests and the event stream.

export interface Cue {
  id: string;
  start: number;
  end: number;
  source: string;
  target: string;
  note: string;
  source_by: string;
  target_by: string;
  target_of: string;
  asr: { logprob?: number; no_speech?: number; ratio?: number; prob?: number } | null;
}

export interface Issue {
  rule: string;
  severity: "error" | "warn" | "info";
  label: string;
  message: string;
  fix: string | null;
  suggestion: string;
}

export interface Term {
  id: string;
  source: string;
  target: string;
  note: string;
  kind: "term" | "asr_fix";
  scope: "shared" | "project";
}

/** A word in the original text that looks like a name and has no fixed translation yet. */
export interface Candidate {
  word: string;
  count: number;
  cues: string[];
  like: string;
}

export interface JobStep {
  key: string;
  label: string;
  status: string;
  progress: number;
}

export interface Job {
  id: string;
  kind: string;
  title: string;
  project: string | null;
  status: "queued" | "running" | "done" | "error" | "cancelled";
  progress: number | null;
  message: string;
  error: string;
  steps: JobStep[];
  created: number;
  ended: number | null;
  result: any;
}

export interface Style {
  font: string;
  size: number;
  bold: boolean;
  color: string;
  outline_color: string;
  outline: number;
  shadow: number;
  margin_v: number;
  bilingual: "none" | "below" | "above";
  source_scale: number;
  source_color: string;
  max_chars: number;
  cover: number;
  cover_color: string;
}

export interface MediaInfo {
  path: string;
  duration_ms: number;
  video: { codec: string; display_width: number; display_height: number; fps: number; hdr: boolean } | null;
  audio: { index: number; codec: string; channels: number; language: string; title: string }[];
}

export interface Project {
  id: string;
  name: string;
  dir: string;
  source: { kind: string; path: string; url?: string };
  media: MediaInfo | null;
  audio_index: number | null;
  preview: { state: string; mode?: string; reason?: string };
  style: Style;
  languages: { source: string; target: string };
  notes: string;
  rev: number;
  stages: Record<string, string>;
  cue_count: number;
  translated_count: number;
  history: { undo: string | null; redo: string | null };
  speech: number[][];
}

export interface IssueSummary {
  error: number;
  warn: number;
  info: number;
  cues: number;
}

export interface AppInfo {
  version: string;
  settings: any;
  projects: { id: string; name: string; dir: string; opened: number; duration_ms: number; source: string }[];
  jobs: Job[];
  fonts: { name: string; label: string }[];
  models: { asr: boolean; llm: boolean };
}

export interface ChangeEvent {
  type: "cues";
  project: string;
  rev: number;
  upsert: Cue[];
  remove: string[];
  issues: Record<string, Issue[]>;
  issue_summary: IssueSummary;
  history: { undo: string | null; redo: string | null };
}

export type CueOp =
  | { op: "set"; id: string; fields: Partial<Cue> }
  | { op: "add"; cue: Partial<Cue> }
  | { op: "del"; id: string };

export async function api<T = any>(path: string, method = "GET", body?: unknown): Promise<T> {
  const reply = await fetch("/api" + path, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!reply.ok) {
    let detail = `请求没有成功（${reply.status}）`;
    try {
      const data = await reply.json();
      if (typeof data.detail === "string") detail = data.detail;
    } catch {
      /* not JSON */
    }
    throw new Error(detail);
  }
  return reply.json();
}

/** The event stream. Reconnects by itself; `onOpen` lets the caller refresh what it may have missed. */
export function connect(onMessage: (message: any) => void, onOpen: () => void): () => void {
  let socket: WebSocket | null = null;
  let closed = false;
  let timer = 0;
  const open = () => {
    socket = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
    socket.onopen = onOpen;
    socket.onmessage = (event) => onMessage(JSON.parse(event.data));
    socket.onclose = () => {
      if (!closed) timer = window.setTimeout(open, 1500);
    };
  };
  open();
  return () => {
    closed = true;
    window.clearTimeout(timer);
    socket?.close();
  };
}
