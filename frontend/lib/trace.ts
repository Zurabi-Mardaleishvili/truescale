// Turning the flat trace into steps for the trace panel (pure functions).

import type { TraceEvent } from "@/lib/types";

export type StepStatus = "running" | "done" | "error" | "info";

export type Step = {
  key: string;
  node: string;
  events: TraceEvent[]; // without node_start / node_end
  status: StepStatus;
  durationMs: number | null; // from node_end
  costUsd: number; // Claude cost of this step (live stream only)
};

/**
 * Consecutive events of one node form a step. A node_start always opens a new
 * step, so research → verifier → research shows two research steps.
 * Events without node_start (the budget and saved-result notes before the graph)
 * get a step of their own.
 */
export function groupSteps(events: TraceEvent[], working: boolean): Step[] {
  const steps: Step[] = [];
  let current: Step | null = null;
  for (const event of events) {
    if (event.kind === "node_start" || current === null || current.node !== event.node || current.status === "done") {
      current = { key: `${event.node}-${event.seq}`, node: event.node, events: [], status: "info", durationMs: null, costUsd: 0 };
      if (event.kind === "node_start") current.status = "running";
      steps.push(current);
    }
    current.costUsd += event.cost_usd_estimate ?? 0;
    if (event.kind === "node_start") continue;
    if (event.kind === "node_end") {
      current.status = current.status === "error" ? "error" : "done";
      current.durationMs = event.duration_ms ?? null;
      continue;
    }
    if (event.kind === "error") current.status = "error";
    current.events.push(event);
  }
  // A step left "running" stays so only while the scan is working and it's the last one.
  steps.forEach((step, i) => {
    if (step.status === "running" && (!working || i !== steps.length - 1)) step.status = "done";
  });
  return steps;
}

export function totalCost(events: TraceEvent[]): number {
  return events.reduce((sum, e) => sum + (e.cost_usd_estimate ?? 0), 0);
}

/**
 * Milliseconds from the first event to the last, or to `now` while working.
 * Never less than the trace's own span: the browser's clock may be behind the server's.
 */
export function elapsedMs(events: TraceEvent[], now: number | null): number | null {
  if (events.length === 0) return null;
  const first = Date.parse(events[0].ts);
  const last = Date.parse(events[events.length - 1].ts);
  if (!Number.isFinite(first) || !Number.isFinite(last)) return null;
  return Math.max(0, last - first, now != null ? now - first : 0);
}

export function formatDuration(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`;
  const s = Math.round(ms / 1000);
  return `${Math.floor(s / 60)} min ${s % 60} s`;
}

export function formatCost(usd: number): string {
  if (usd === 0) return "$0";
  return usd < 0.01 ? `$${usd.toFixed(4)}` : `$${usd.toFixed(3)}`;
}

/** A piece of a summary: plain text, a link to a page, or a web search. */
export type Part = { text: string; href?: string; kind?: "url" | "search" };

const URL_PATTERN = /https?:\/\/[^\s“”"'<>()…]+/g;
const SEARCH_PATTERN = /^(Searching the web: )“(.+)”$/;

function trimUrl(url: string): string {
  return url.replace(/[.,;:!?]+$/, ""); // sentence punctuation after a URL
}

/**
 * Split a summary into text and links: the query of "Searching the web: “…”"
 * links to a web search; full URLs link to the page. A URL the backend cut
 * short ("…" right after it) stays text, since it would lead nowhere.
 */
export function summaryParts(summary: string): Part[] {
  const search = SEARCH_PATTERN.exec(summary);
  if (search) {
    return [
      { text: search[1] },
      { text: `“${search[2]}”`, href: `https://www.google.com/search?q=${encodeURIComponent(search[2])}`, kind: "search" },
    ];
  }
  const parts: Part[] = [];
  let at = 0;
  for (const match of summary.matchAll(URL_PATTERN)) {
    const url = trimUrl(match[0]);
    const start = match.index ?? 0;
    const end = start + url.length;
    if (summary[start + match[0].length] === "…") continue;
    if (start > at) parts.push({ text: summary.slice(at, start) });
    parts.push({ text: url, href: url, kind: "url" });
    at = end;
  }
  if (at < summary.length) parts.push({ text: summary.slice(at) });
  return parts;
}

/** "https://www.intexcorp.com/products/28273-pool" → "intexcorp.com/products/28273-pool", shortened. */
export function shortUrl(url: string, limit = 48): string {
  let text = url;
  try {
    const parsed = new URL(url);
    text = parsed.hostname.replace(/^www\./, "") + (parsed.pathname === "/" ? "" : parsed.pathname);
  } catch {
    // not a URL: show as is
  }
  return text.length <= limit ? text : `${text.slice(0, limit - 1)}…`;
}
