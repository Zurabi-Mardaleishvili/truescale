import type { TraceEvent, TraceKind } from "@/lib/types";

const NODE_LABELS: Record<string, string> = {
  fetch_page: "Fetch page",
  parse_structured: "Read product data",
  research_agent: "Research",
  verifier: "Verify",
  human_confirm: "Confirm",
  build_fitbox: "Build Fit Box",
  publish: "Publish",
  backend: "Server",
};

const DOT: Record<TraceKind, string> = {
  node_start: "bg-blue-500",
  tool_call: "bg-neutral-400",
  tool_result: "bg-neutral-400",
  decision: "bg-emerald-500",
  retry: "bg-amber-500",
  warning: "bg-amber-500",
  error: "bg-red-500",
  node_end: "bg-neutral-300 dark:bg-neutral-600",
};

function nodeLabel(node: string): string {
  return NODE_LABELS[node] ?? node;
}

function seconds(ms: number): string {
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`;
}

function Row({ event }: { event: TraceEvent }) {
  const isEnd = event.kind === "node_end";
  const tone =
    event.kind === "error"
      ? "text-red-700 dark:text-red-400"
      : event.kind === "warning" || event.kind === "retry"
        ? "text-amber-700 dark:text-amber-400"
        : isEnd
          ? "text-neutral-500 dark:text-neutral-400"
          : "";
  return (
    <li className="flex gap-3 py-1.5">
      <span className={`mt-1.5 size-2 shrink-0 rounded-full ${DOT[event.kind]}`} aria-hidden />
      <div className="min-w-0 flex-1">
        <span className="mr-2 text-xs font-semibold uppercase tracking-wide text-neutral-500 dark:text-neutral-400">
          {nodeLabel(event.node)}
        </span>
        <span className={`text-sm break-words ${tone} ${event.kind === "decision" ? "font-medium" : ""}`}>
          {isEnd ? "done" : event.summary}
        </span>
      </div>
      {event.duration_ms != null && (
        <span className="shrink-0 text-xs tabular-nums text-neutral-500 dark:text-neutral-400">
          {seconds(event.duration_ms)}
        </span>
      )}
    </li>
  );
}

type Props = {
  events: TraceEvent[];
  working: boolean;
};

/** The live trace: every step the agent takes, as it happens. */
export function TracePanel({ events, working }: Props) {
  return (
    <section className="rounded-2xl border border-neutral-200 bg-white p-4 dark:border-neutral-800 dark:bg-neutral-900">
      <h2 className="mb-2 text-sm font-semibold">What the agent is doing</h2>
      <ol aria-live="polite" className="divide-y divide-neutral-100 dark:divide-neutral-800">
        {events.map((event) => (
          <Row key={event.seq} event={event} />
        ))}
      </ol>
      {working && (
        <p className="mt-2 flex items-center gap-2 text-sm text-neutral-500 dark:text-neutral-400">
          <span className="size-3 animate-spin rounded-full border-2 border-blue-500 border-t-transparent" aria-hidden />
          Working…
        </p>
      )}
    </section>
  );
}

export function TraceSkeleton() {
  return (
    <section className="animate-pulse rounded-2xl border border-neutral-200 p-4 dark:border-neutral-800">
      <div className="mb-3 h-4 w-40 rounded bg-neutral-200 dark:bg-neutral-800" />
      {[0, 1, 2].map((i) => (
        <div key={i} className="mb-2 h-3 w-full rounded bg-neutral-100 dark:bg-neutral-800" />
      ))}
    </section>
  );
}
