// The one video element, reachable from the list, the timeline and the shortcuts without passing props around.
// Time lives outside React state: the timeline reads it every animation frame, the rest listens for coarse steps.

import { useSyncExternalStore } from "react";
import { Cue } from "../api";

type Listener = () => void;

class Player {
  video: HTMLVideoElement | null = null;
  time = 0; // ms on the project clock
  duration = 0;
  playing = false;
  rate = 1;
  private stopAt: number | null = null;
  private frame = 0;
  private listeners = new Set<Listener>(); // every frame while playing, and on every seek
  private coarse = new Set<Listener>(); // play/pause/rate/duration and about ten times a second
  private lastCoarse = -1;

  attach(video: HTMLVideoElement) {
    this.video = video;
    const sync = () => {
      this.playing = !video.paused && !video.ended;
      this.duration = Number.isFinite(video.duration) ? video.duration * 1000 : this.duration;
      this.rate = video.playbackRate;
      this.emit(true);
      if (this.playing) this.loop();
    };
    for (const name of ["play", "pause", "ended", "durationchange", "ratechange", "seeked", "loadedmetadata"]) video.addEventListener(name, sync);
    video.addEventListener("timeupdate", () => {
      if (!this.playing) this.tick();
    });
    sync();
  }

  detach() {
    cancelAnimationFrame(this.frame);
    this.video = null;
    this.playing = false;
  }

  private loop = () => {
    cancelAnimationFrame(this.frame);
    const step = () => {
      this.tick();
      if (this.playing) this.frame = requestAnimationFrame(step);
    };
    this.frame = requestAnimationFrame(step);
  };

  private tick() {
    if (!this.video) return;
    this.time = this.video.currentTime * 1000;
    if (this.stopAt !== null && this.time >= this.stopAt) {
      this.stopAt = null;
      this.video.pause();
    }
    this.emit(false);
  }

  private emit(force: boolean) {
    this.listeners.forEach((listener) => listener());
    const bucket = Math.floor(this.time / 100);
    if (force || bucket !== this.lastCoarse) {
      this.lastCoarse = bucket;
      this.coarse.forEach((listener) => listener());
    }
  }

  seek(ms: number) {
    this.stopAt = null;
    this.time = Math.max(0, Math.min(this.duration || ms, ms));
    if (this.video) this.video.currentTime = this.time / 1000;
    this.emit(true);
  }

  play() {
    void this.video?.play().catch(() => undefined);
  }

  pause() {
    this.stopAt = null;
    this.video?.pause();
  }

  toggle() {
    if (this.playing) this.pause();
    else this.play();
  }

  /** Show a cue: land a little inside it, so the frame on screen is one the subtitle is drawn on. */
  seekToCue(cue: { start: number; end: number }) {
    this.seek(Math.min(cue.start + 50, (cue.start + cue.end) / 2));
  }

  /** Play one stretch (a cue) and stop at its end. */
  playRange(start: number, end: number) {
    this.seek(Math.max(0, start - 80));
    this.stopAt = end + 120;
    this.play();
  }

  setRate(rate: number) {
    if (this.video) this.video.playbackRate = rate;
  }

  onFrame(listener: Listener): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  onCoarse = (listener: Listener): (() => void) => {
    this.coarse.add(listener);
    return () => this.coarse.delete(listener);
  };
}

export const player = new Player();

/** Re-renders about ten times a second while playing; enough for clocks and highlights. */
export function usePlayerClock(): { time: number; playing: boolean; duration: number; rate: number } {
  const key = useSyncExternalStore(player.onCoarse, () => `${Math.floor(player.time / 100)}|${player.playing}|${Math.round(player.duration)}|${player.rate}`);
  void key;
  return { time: player.time, playing: player.playing, duration: player.duration, rate: player.rate };
}

/** Index of the cue shown at `time`, or -1. `cues` are in time order. */
export function cueIndexAt(cues: Cue[], time: number): number {
  let low = 0;
  let high = cues.length - 1;
  let found = -1;
  while (low <= high) {
    const middle = (low + high) >> 1;
    if (cues[middle].start <= time) {
      found = middle;
      low = middle + 1;
    } else high = middle - 1;
  }
  for (let index = found; index >= 0 && index > found - 4; index--) if (cues[index].end > time) return index;
  return -1;
}

export function clock(ms: number, withTenths = true): string {
  const total = Math.max(0, ms);
  const hours = Math.floor(total / 3600000);
  const minutes = Math.floor(total / 60000) % 60;
  const seconds = Math.floor(total / 1000) % 60;
  const head = hours ? `${hours}:${String(minutes).padStart(2, "0")}` : String(minutes);
  const tail = withTenths ? "." + String(Math.floor((total % 1000) / 10)).padStart(2, "0") : "";
  return `${head}:${String(seconds).padStart(2, "0")}${tail}`;
}

/** "1:23.45", "83.45" or "1:02:03.4" → ms, or null if it is not a time. */
export function parseClock(text: string): number | null {
  const match = text.trim().match(/^(?:(\d+):)?(?:(\d+):)?(\d+)(?:[.,](\d{1,3}))?$/);
  if (!match) return null;
  const [, a, b, c, fraction] = match;
  const parts = [a, b, c].filter((part) => part !== undefined).map(Number);
  let seconds = 0;
  for (const part of parts) seconds = seconds * 60 + part;
  return seconds * 1000 + (fraction ? Number(fraction.padEnd(3, "0")) : 0);
}
