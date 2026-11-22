import type { ScanView } from "@/lib/types";

/** What the result page's viewer shows. */
export type Shown = "fitbox" | "model";

export type ModelStatusLine = { tone: "progress" | "problem"; text: string };

export const SCAN_POLL_MS = 2000; // while the Fit Box is being built
export const MODEL_POLL_MS = 5000; // while the 3D model is queued or generating

export function modelPending(view: ScanView): boolean {
  return view.model_status === "queued" || view.model_status === "generating";
}

/** How often /r/[id] polls GET /scans/{id}; null when nothing is left to wait for. */
export function pollIntervalMs(view: ScanView | null): number | null {
  if (view === null || view.status === "running") return SCAN_POLL_MS;
  if (view.status === "done" && modelPending(view)) return MODEL_POLL_MS;
  return null;
}

/**
 * The 3D model once it exists, unless the visitor picked with the toggle.
 * A choice of "model" falls back to the Fit Box while there's no model.
 */
export function shownFor(view: ScanView, choice: Shown | null): Shown {
  const shown = choice ?? (view.model_url ? "model" : "fitbox");
  return shown === "model" && !view.model_url ? "fitbox" : shown;
}

/** One line under the viewer about the 3D model; null when there's nothing to say. */
export function modelStatusLine(view: ScanView): ModelStatusLine | null {
  if (view.status !== "done") return null;
  switch (view.model_status) {
    case "queued":
    case "generating":
      return { tone: "progress", text: "Building the 3D model, usually about a minute" };
    case "failed":
    case "skipped":
      return { tone: "problem", text: `3D model unavailable: ${view.model_error ?? "something went wrong"}` };
    default:
      return null;
  }
}
