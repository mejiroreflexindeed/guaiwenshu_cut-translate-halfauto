// The timeline: waveform, subtitle blocks and the playhead on one canvas. Blocks are moved and resized by
// dragging; the wheel scrolls, Ctrl+wheel zooms around the pointer. Drawn every frame straight from the player's
// clock, so it never waits on React.

import { Minus, Plus } from "lucide-react";
import { useEffect, useRef } from "react";
import { Cue } from "../api";
import { clock, player } from "../lib/player";
import { useApp, worstSeverity } from "../store";

const RULER = 20;
const EDGE = 6; // px from a block edge that grabs the edge instead of the block
const COLORS = { bg: "#111317", ruler: "#8d95a3", grid: "#22262d", wave: "#3f6f8f", speech: "rgba(79,195,161,0.07)", block: "#2b3a52", blockSel: "#4a6ea5",
  text: "#dfe5ee", head: "#f2a03d", error: "#f0616d", warn: "#e6b450", info: "#6aa9f0" };

interface Drag {
  kind: "seek" | "move" | "start" | "end";
  id?: string;
  originX: number;
  originStart: number;
  originEnd: number;
  floor: number;
  ceiling: number;
  moved: boolean;
}

export function Timeline() {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const view = useRef({ pxPerSec: 90, left: 0, width: 800, height: 170, follow: true }); // left: ms at the left edge
  const peaks = useRef<Uint8Array | null>(null);
  const override = useRef<Record<string, { start: number; end: number }>>({}); // times while dragging, before they are saved
  const drag = useRef<Drag | null>(null);
  const hover = useRef<{ id: string; edge: "start" | "end" | "body" } | null>(null);
  const projectId = useApp((state) => state.project?.id);
  const hasPeaks = useApp((state) => Boolean(state.project?.stages.prepare));

  useEffect(() => {
    peaks.current = null;
    if (!projectId || !hasPeaks) return;
    let cancelled = false;
    fetch(`/api/projects/${projectId}/peaks`)
      .then((reply) => (reply.ok ? reply.arrayBuffer() : null))
      .then((buffer) => {
        if (buffer && !cancelled) peaks.current = new Uint8Array(buffer);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [projectId, hasPeaks]);

  useEffect(() => {
    const canvas = canvasRef.current!;
    const context = canvas.getContext("2d")!;
    let frame = 0;
    const state = view.current;

    const resize = () => {
      state.width = Math.max(100, canvas.clientWidth);
      state.height = Math.max(60, canvas.clientHeight);
      canvas.width = Math.round(state.width * devicePixelRatio);
      canvas.height = Math.round(state.height * devicePixelRatio);
    };
    const observer = new ResizeObserver(resize);
    observer.observe(canvas);
    resize();

    const toX = (ms: number) => ((ms - state.left) / 1000) * state.pxPerSec;
    const toMs = (x: number) => state.left + (x / state.pxPerSec) * 1000;
    const times = (cue: Cue) => override.current[cue.id] ?? cue;

    const draw = () => {
      const { cues, selection, issues, project } = useApp.getState();
      const duration = project?.media?.duration_ms || player.duration || 0;
      const span = (state.width / state.pxPerSec) * 1000;
      if (player.playing && state.follow && !drag.current) {
        if (player.time > state.left + span * 0.88 || player.time < state.left) state.left = Math.max(0, player.time - span * 0.12);
      }
      state.left = Math.max(0, Math.min(Math.max(0, duration - span * 0.5), state.left));
      const right = state.left + span;
      const waveTop = RULER;
      const blockHeight = Math.min(46, Math.max(30, state.height * 0.3));
      const waveHeight = state.height - RULER - blockHeight - 8;
      const blockTop = RULER + waveHeight + 4;

      context.setTransform(devicePixelRatio, 0, 0, devicePixelRatio, 0, 0);
      context.fillStyle = COLORS.bg;
      context.fillRect(0, 0, state.width, state.height);

      // ruler
      const steps = [100, 200, 500, 1000, 2000, 5000, 10000, 30000, 60000, 300000, 600000];
      const step = steps.find((value) => (value / 1000) * state.pxPerSec >= 70) ?? 600000;
      context.font = "11px Consolas, monospace";
      context.textBaseline = "middle";
      for (let tick = Math.floor(state.left / step) * step; tick < right; tick += step) {
        const x = Math.round(toX(tick)) + 0.5;
        context.strokeStyle = COLORS.grid;
        context.beginPath();
        context.moveTo(x, RULER - 5);
        context.lineTo(x, state.height);
        context.stroke();
        context.fillStyle = COLORS.ruler;
        context.fillText(clock(tick, step < 1000), x + 4, RULER / 2);
      }

      // where a voice was detected
      context.fillStyle = COLORS.speech;
      for (const [from, to] of project?.speech ?? []) {
        if (to < state.left || from > right) continue;
        context.fillRect(toX(from), waveTop, Math.max(1, toX(to) - toX(from)), waveHeight);
      }

      // waveform: one column per pixel, the loudest peak in its time span
      const data = peaks.current;
      if (data) {
        context.fillStyle = COLORS.wave;
        const middle = waveTop + waveHeight / 2;
        const perPixel = 100 / state.pxPerSec; // peak values (10 ms each) per pixel
        for (let x = 0; x < state.width; x++) {
          const first = Math.floor(toMs(x) / 10);
          const last = Math.min(data.length, Math.max(first + 1, Math.ceil(first + perPixel)));
          let peak = 0;
          for (let index = Math.max(0, first); index < last; index++) if (data[index] > peak) peak = data[index];
          if (peak) {
            const half = Math.max(0.5, (Math.sqrt(peak / 255) * waveHeight) / 2);
            context.fillRect(x, middle - half, 1, half * 2);
          }
        }
      }

      // subtitle blocks
      const chosen = new Set(selection);
      context.textBaseline = "middle";
      context.font = '12px "Segoe UI", "Microsoft YaHei UI", sans-serif';
      for (const cue of cues) {
        const { start, end } = times(cue);
        if (end < state.left) continue;
        if (start > right) break;
        const x = toX(start);
        const width = Math.max(2, toX(end) - x);
        const selected = chosen.has(cue.id);
        context.fillStyle = selected ? COLORS.blockSel : COLORS.block;
        context.beginPath();
        context.roundRect(x, blockTop, width, blockHeight, 4);
        context.fill();
        const severity = worstSeverity(issues[cue.id]);
        if (severity) {
          context.fillStyle = COLORS[severity];
          context.fillRect(x + 2, blockTop + blockHeight - 4, Math.max(1, width - 4), 2);
        }
        if (width > 26) {
          context.save();
          context.beginPath();
          context.rect(x + 5, blockTop, width - 10, blockHeight);
          context.clip();
          context.fillStyle = COLORS.text;
          const label = (cue.target || cue.source).replace(/\n/g, " ");
          context.fillText(label, x + 6, blockTop + blockHeight / 2 - 1);
          context.restore();
        }
        if (selected) {
          context.fillStyle = "rgba(255,255,255,0.75)";
          context.fillRect(x, blockTop + 6, 2, blockHeight - 12);
          context.fillRect(x + width - 2, blockTop + 6, 2, blockHeight - 12);
        }
      }

      // playhead
      const headX = Math.round(toX(player.time)) + 0.5;
      context.strokeStyle = COLORS.head;
      context.lineWidth = 1.5;
      context.beginPath();
      context.moveTo(headX, 0);
      context.lineTo(headX, state.height);
      context.stroke();
      context.lineWidth = 1;
      context.fillStyle = COLORS.head;
      context.beginPath();
      context.moveTo(headX - 5, 0);
      context.lineTo(headX + 5, 0);
      context.lineTo(headX, 7);
      context.fill();
      frame = requestAnimationFrame(draw);
    };
    frame = requestAnimationFrame(draw);

    const hit = (x: number, y: number): { cue: Cue; edge: "start" | "end" | "body" } | null => {
      const blockHeight = Math.min(46, Math.max(30, state.height * 0.3));
      const blockTop = state.height - blockHeight - 4;
      if (y < blockTop) return null;
      const { cues, selection } = useApp.getState();
      let best: { cue: Cue; edge: "start" | "end" | "body" } | null = null;
      for (const cue of cues) {
        const left = toX(cue.start);
        const rightEdge = toX(cue.end);
        if (x < left - EDGE || x > rightEdge + EDGE) continue;
        const wide = rightEdge - left > EDGE * 3;
        const edge = wide && x < left + EDGE ? "start" : wide && x > rightEdge - EDGE ? "end" : "body";
        const candidate = { cue, edge: x < left || x > rightEdge ? (x < left ? "start" : "end") : edge } as const;
        if (!best || selection.includes(cue.id)) best = candidate;
      }
      return best;
    };

    const local = (event: MouseEvent) => {
      const rect = canvas.getBoundingClientRect();     // the canvas may be shown scaled; work in its own layout pixels
      return { x: ((event.clientX - rect.left) * canvas.clientWidth) / (rect.width || 1), y: ((event.clientY - rect.top) * canvas.clientHeight) / (rect.height || 1) };
    };

    const down = (event: MouseEvent) => {
      if (event.button !== 0) return;
      const { x, y } = local(event);
      const target = hit(x, y);
      const store = useApp.getState();
      if (!target) {
        drag.current = { kind: "seek", originX: x, originStart: 0, originEnd: 0, floor: 0, ceiling: 0, moved: false };
        player.seek(toMs(x));
        return;
      }
      const { cue, edge } = target;
      if (event.shiftKey) store.select(cue.id, "range");
      else if (event.ctrlKey) store.select(cue.id, "toggle");
      else if (!store.selection.includes(cue.id)) store.selectMany([cue.id]);
      const index = store.cues.findIndex((item) => item.id === cue.id);
      drag.current = {
        kind: edge === "body" ? "move" : edge,
        id: cue.id,
        originX: x,
        originStart: cue.start,
        originEnd: cue.end,
        floor: index > 0 ? store.cues[index - 1].end : 0,
        ceiling: index + 1 < store.cues.length ? store.cues[index + 1].start : Number.MAX_SAFE_INTEGER,
        moved: false,
      };
    };

    const move = (event: MouseEvent) => {
      const { x, y } = local(event);
      const active = drag.current;
      if (!active) {
        const target = hit(x, y);
        hover.current = target ? { id: target.cue.id, edge: target.edge } : null;
        canvas.style.cursor = target ? (target.edge === "body" ? "grab" : "ew-resize") : "default";
        return;
      }
      if (active.kind === "seek") {
        player.seek(toMs(x));
        return;
      }
      if (!active.moved && Math.abs(x - active.originX) < 3) return;
      active.moved = true;
      const snap = (value: number) => {
        const near = (6 / state.pxPerSec) * 1000;
        return Math.abs(value - player.time) < near ? Math.round(player.time / 10) * 10 : Math.round(value / 10) * 10;
      };
      const delta = ((x - active.originX) / state.pxPerSec) * 1000;
      let start = active.originStart;
      let end = active.originEnd;
      if (active.kind === "start") start = Math.max(active.floor, Math.min(end - 100, snap(start + delta)));
      else if (active.kind === "end") end = Math.min(active.ceiling, Math.max(start + 100, snap(end + delta)));
      else {
        const length = end - start;
        start = Math.max(active.floor, Math.min(active.ceiling - length, snap(start + delta)));
        end = start + length;
      }
      override.current = { [active.id!]: { start, end } };
      canvas.style.cursor = active.kind === "move" ? "grabbing" : "ew-resize";
    };

    const up = () => {
      const active = drag.current;
      drag.current = null;
      if (!active || active.kind === "seek") return;
      const store = useApp.getState();
      const changed = override.current[active.id!];
      if (active.moved && changed) {
        void store.ops("调整时间", [{ op: "set", id: active.id!, fields: changed }]).then(() => (override.current = {}));
      } else {
        override.current = {};
        const cue = store.cues.find((item) => item.id === active.id);
        if (cue) player.seekToCue(cue);
      }
    };

    const doubleClick = (event: MouseEvent) => {
      const { x, y } = local(event);
      const target = hit(x, y);
      if (target) {
        useApp.getState().selectMany([target.cue.id]);
        useApp.getState().setEditing({ id: target.cue.id, field: "target" });
      }
    };

    const wheel = (event: WheelEvent) => {
      event.preventDefault();
      const { x } = local(event);
      if (event.ctrlKey) {
        const anchor = toMs(x);
        state.pxPerSec = Math.max(4, Math.min(600, state.pxPerSec * (event.deltaY < 0 ? 1.25 : 0.8)));
        state.left = anchor - (x / state.pxPerSec) * 1000;
      } else {
        state.left += ((event.deltaY + event.deltaX) / state.pxPerSec) * 1000;
        state.follow = false;
        window.clearTimeout((wheel as any).timer);
        (wheel as any).timer = window.setTimeout(() => (state.follow = true), 2500);
      }
    };

    canvas.addEventListener("mousedown", down);
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
    canvas.addEventListener("dblclick", doubleClick);
    canvas.addEventListener("wheel", wheel, { passive: false });
    // when something is selected elsewhere, bring it into view
    const unsubscribe = useApp.subscribe((current, previous) => {
      if (current.selection !== previous.selection && current.selection.length === 1 && !drag.current) {
        const cue = current.cues.find((item) => item.id === current.selection[0]);
        const span = (state.width / state.pxPerSec) * 1000;
        if (cue && (cue.start < state.left || cue.end > state.left + span)) state.left = Math.max(0, cue.start - span * 0.25);
      }
    });
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      unsubscribe();
      canvas.removeEventListener("mousedown", down);
      window.removeEventListener("mousemove", move);
      window.removeEventListener("mouseup", up);
      canvas.removeEventListener("dblclick", doubleClick);
      canvas.removeEventListener("wheel", wheel);
    };
  }, []);

  const zoom = (factor: number) => {
    const state = view.current;
    const centre = state.left + ((state.width / 2) / state.pxPerSec) * 1000;
    state.pxPerSec = Math.max(4, Math.min(600, state.pxPerSec * factor));
    state.left = centre - ((state.width / 2) / state.pxPerSec) * 1000;
  };
  return (
    <div className="timeline">
      <canvas ref={canvasRef} />
      <div className="zoom">
        <button className="btn icon ghost" title="缩小" onClick={() => zoom(0.7)}>
          <Minus />
        </button>
        <button className="btn icon ghost" title="放大" onClick={() => zoom(1.4)}>
          <Plus />
        </button>
      </div>
    </div>
  );
}
