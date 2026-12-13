// The preview: the video with the subtitles drawn by libass (compiled to WebAssembly) — the same renderer and the
// same ASS text that the final burn-in uses, so the preview is what the export will look like.

import JASSUB from "jassub";
import workerUrl from "jassub/dist/jassub-worker.js?url";
import legacyWasmUrl from "jassub/dist/jassub-worker.wasm.js?url";
import wasmUrl from "jassub/dist/jassub-worker.wasm?url";
import modernWasmUrl from "jassub/dist/jassub-worker-modern.wasm?url";
import { Pause, Play, Repeat1 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { playSelected } from "../lib/actions";
import { clock, player, usePlayerClock } from "../lib/player";
import { useApp } from "../store";

export function PlayerView() {
  const project = useApp((state) => state.project)!;
  const jobs = useApp((state) => state.jobs);
  const videoRef = useRef<HTMLVideoElement>(null);
  const renderer = useRef<any>(null);
  const [ready, setReady] = useState(false);
  const previewReady = project.preview.state === "ready";
  const video = project.media?.video;
  const ratio = video ? `${video.display_width} / ${video.display_height}` : "16 / 9";
  const fontKey = `${project.style.font}|${project.style.bold}`;
  const previewJob = Object.values(jobs).find((job) => job.project === project.id && job.kind === "preview" && (job.status === "running" || job.status === "queued"));

  useEffect(() => {
    const element = videoRef.current;
    if (!element || !previewReady) return;
    player.attach(element);
    return () => player.detach();
  }, [previewReady, project.id]);

  // (re)create the subtitle renderer when the video or the font changes
  useEffect(() => {
    const element = videoRef.current;
    if (!element || !previewReady) return;
    let cancelled = false;
    setReady(false);
    (async () => {
      const bold = project.style.bold ? 1 : 0;
      const family = encodeURIComponent(project.style.font);
      const { count } = await api<{ count: number }>(`/fonts/list?family=${family}&bold=${bold}`);
      const fonts = Array.from({ length: count }, (_, index) => `/api/fonts/file?family=${family}&bold=${bold}&index=${index}`);
      const subContent = await (await fetch(`/api/projects/${project.id}/subtitles.ass`)).text();
      if (cancelled) return;
      renderer.current = new JASSUB({
        video: element,
        subContent,
        workerUrl,
        wasmUrl,
        modernWasmUrl,
        legacyWasmUrl,
        fonts,
        fallbackFont: project.style.font.toLowerCase(),
        availableFonts: fonts.length ? { [project.style.font.toLowerCase()]: fonts[0] } : undefined,
      });
      setReady(true);
    })().catch(() => undefined);
    return () => {
      cancelled = true;
      try {
        renderer.current?.destroy();
      } catch {
        /* already gone */
      }
      renderer.current = null;
    };
  }, [previewReady, project.id, fontKey]);

  // any change to the cues or the style: hand the renderer the new ASS (debounced while typing or dragging)
  const styleKey = JSON.stringify(project.style);
  useEffect(() => {
    if (!ready) return;
    const timer = window.setTimeout(async () => {
      const text = await (await fetch(`/api/projects/${project.id}/subtitles.ass`)).text();
      renderer.current?.setTrack(text);
      const element = videoRef.current;      // paused: no new video frame will ask for a redraw, so ask for one here
      if (element && element.paused) renderer.current?._demandRender?.({ mediaTime: element.currentTime, width: element.videoWidth, height: element.videoHeight });
    }, 180);
    return () => window.clearTimeout(timer);
  }, [project.rev, styleKey, ready]);

  return (
    <div className="player">
      <div className="stage-video" style={{ aspectRatio: ratio }}>
        {previewReady ? (
          <div className="video-wrap">
            <video ref={videoRef} src={`/api/projects/${project.id}/video`} preload="auto" onClick={() => player.toggle()} />
          </div>
        ) : (
          <div className="placeholder">
            {project.preview.state === "failed" ? (
              <div>预览没有生成成功，但识别、翻译和导出不受影响。</div>
            ) : project.source.kind === "url" && !project.media ? (
              <div>正在下载视频…</div>
            ) : (
              <>
                <div>正在准备预览{project.preview.reason ? `（${project.preview.reason}）` : ""}…</div>
                <div className={`bar ${previewJob?.progress ? "" : "indeterminate"}`} style={{ width: 220 }}>
                  <i style={{ width: `${(previewJob?.progress ?? 0) * 100}%` }} />
                </div>
                <div style={{ fontSize: 12 }}>识别和翻译不用等它，已经在进行。</div>
              </>
            )}
          </div>
        )}
      </div>
      <Transport disabled={!previewReady} />
    </div>
  );
}

function Transport({ disabled }: { disabled: boolean }) {
  const { time, playing, duration, rate } = usePlayerClock();
  const total = duration || useApp.getState().project?.media?.duration_ms || 0;
  return (
    <div className="transport">
      <button className="btn icon primary" disabled={disabled} title="播放 / 暂停（空格）" onClick={() => player.toggle()}>
        {playing ? <Pause /> : <Play />}
      </button>
      <button className="btn icon ghost" disabled={disabled} title="只播放选中的这一句（Ctrl+空格）" onClick={playSelected}>
        <Repeat1 />
      </button>
      <span className="time">
        <b>{clock(time)}</b> / {clock(total, false)}
      </span>
      <input className="grow" type="range" min={0} max={Math.max(1, total)} step={100} value={Math.min(time, total)} disabled={disabled} onChange={(event) => player.seek(Number(event.target.value))} />
      <select className="field" style={{ width: 64 }} value={rate} disabled={disabled} title="播放速度" onChange={(event) => player.setRate(Number(event.target.value))}>
        {[0.5, 0.75, 1, 1.25, 1.5, 2].map((value) => (
          <option key={value} value={value}>
            {value}×
          </option>
        ))}
      </select>
    </div>
  );
}
