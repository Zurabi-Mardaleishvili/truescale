// Demo safety (plan section 10): replay mode and the offline build.
//
// Replay mode: opening the paste page with ?replay=1 turns it on for this tab
// (sessionStorage), ?replay=0 turns it off. While it's on, apiFetch sends
// x-demo-replay: 1, and the backend streams the recording of a demo URL with
// its original timing instead of running the graph (agent-service/app/demo/replay.py).
//
// Offline build: with NEXT_PUBLIC_OFFLINE=1 at build time, the result page of a
// replayed scan loads its GLBs from /demo/<slug>.glb (frontend/public/demo/,
// written by scripts/record_demo.py) instead of Supabase Storage.

import type { ScanView } from "@/lib/types";

const REPLAY_KEY = "truescale.demoReplay";

export const OFFLINE = process.env.NEXT_PUBLIC_OFFLINE === "1";

/** What ?replay= asks for: true (1), false (0) or null (absent or anything else). */
export function replayFlagFromSearch(search: string): boolean | null {
  const value = new URLSearchParams(search).get("replay");
  if (value === "1") return true;
  if (value === "0") return false;
  return null;
}

export function isReplayOn(): boolean {
  if (typeof window === "undefined") return false;
  try {
    return window.sessionStorage.getItem(REPLAY_KEY) === "1";
  } catch {
    return false; // storage blocked
  }
}

/**
 * On the paste page: store the ?replay= flag, then take it out of the address
 * bar so the audience doesn't see it.
 */
export function applyReplayParam(): void {
  const flag = replayFlagFromSearch(window.location.search);
  if (flag === null) return;
  try {
    if (flag) window.sessionStorage.setItem(REPLAY_KEY, "1");
    else window.sessionStorage.removeItem(REPLAY_KEY);
  } catch {
    // Storage blocked: replay stays off.
  }
  const url = new URL(window.location.href);
  url.searchParams.delete("replay");
  window.history.replaceState(window.history.state, "", url.pathname + url.search + url.hash);
}

type Files = Pick<ScanView, "fitbox_url" | "model_url">;

/** The GLBs to show: the local demo copies in an offline build, else the view's own URLs. */
export function viewFiles(view: ScanView, offline: boolean = OFFLINE): Files {
  if (!offline || !view.demo_slug) return { fitbox_url: view.fitbox_url, model_url: view.model_url };
  const base = `/demo/${encodeURIComponent(view.demo_slug)}`;
  return {
    fitbox_url: view.fitbox_url ? `${base}.glb` : null,
    model_url: view.model_url ? `${base}.model.glb` : null,
  };
}
