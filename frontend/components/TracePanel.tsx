"use client";

import { useEffect, useState } from "react";
import {
  CheckIcon,
  ClockIcon,
  CoinIcon,
  DecisionIcon,
  ErrorIcon,
  GlobeIcon,
  ResultIcon,
  RetryIcon,
  SearchIcon,
  Spinner,
  ToolIcon,
  WarningIcon,
} from "@/components/Icons";
import {
  type Step,
  elapsedMs,
  formatCost,
  formatDuration,
  groupSteps,
  shortUrl,
  summaryParts,
  totalCost,
} from "@/lib/trace";
import type { TraceEvent } from "@/lib/types";

const NODE_LABELS: Record<string, { label: string; hint?: string }> = {
  budget: { label: "AI budget" },
  recall: { label: "Saved results", hint: "confirmed sizes from earlier scans" },
  fetch_page: { label: "Fetch the page" },
  parse_structured: { label: "Read the product data", hint: "store data, page text" },
  research_agent: { label: "Research the web", hint: "Claude Sonnet" },
  verifier: { label: "Verify the numbers", hint: "rules + Claude judge" },
  human_confirm: { label: "Your check" },
  build_fitbox: { label: "Build the Fit Box" },
  publish: { label: "Publish" },
  model3d: { label: "Build the 3D model", hint: "TRELLIS.2 on Hugging Face" },
  backend: { label: "Server" },
};

function nodeInfo(node: string) {
  return NODE_LABELS[node] ?? { label: node };
}

/** The icon and colour of an event, by kind; searches and page reads get their own. */
function EventIcon({ event }: { event: TraceEvent }) {
  const cls = "size-4 shrink-0";
  switch (event.kind) {
    case "tool_call":
      if (event.summary.startsWith("Searching the web")) return <SearchIcon className={`${cls} text-blue-600 dark:text-blue-400`} />;
      if (/^(Reading|Fetching|Opening)\b/.test(event.summary)) return <GlobeIcon className={`${cls} text-blue-600 dark:text-blue-400`} />;
      return <ToolIcon className={`${cls} text-blue-600 dark:text-blue-400`} />;
    case "tool_result":
      return <ResultIcon className={`${cls} text-neutral-500 dark:text-neutral-400`} />;
    case "decision":
      return <DecisionIcon className={`${cls} text-emerald-600 dark:text-emerald-400`} />;
    case "retry":
      return <RetryIcon className={`${cls} text-amber-600 dark:text-amber-400`} />;
    case "warning":
      return <WarningIcon className={`${cls} text-amber-600 dark:text-amber-400`} />;
    case "error":
      return <ErrorIcon className={`${cls} text-red-600 dark:text-red-400`} />;
    default:
      return <span className="size-4 shrink-0" />;
  }
}

const TONE: Partial<Record<TraceEvent["kind"], string>> = {
  decision: "font-medium text-neutral-900 dark:text-neutral-100",
  warning: "text-amber-800 dark:text-amber-300",
  retry: "text-amber-800 dark:text-amber-300",
  error: "text-red-700 dark:text-red-400",
};

function Summary({ summary }: { summary: string }) {
  return (
    <>
      {summaryParts(summary).map((part, i) =>
        part.href ? (
          <a
            key={i}
            href={part.href}
            target="_blank"
            rel="noopener noreferrer"
            title={part.href}
            className="font-medium text-blue-700 underline decoration-blue-300 underline-offset-2 hover:decoration-blue-700 dark:text-blue-300 dark:decoration-blue-700"
          >
            {part.kind === "url" ? shortUrl(part.text) : part.text}
          </a>
        ) : (
          <span key={i}>{part.text}</span>
        ),
      )}
    </>
  );
}

function EventRow({ event }: { event: TraceEvent }) {
  return (
    <li className="flex gap-2.5 py-1">
      <span className="mt-0.5">
        <EventIcon event={event} />
      </span>
      <p className={`min-w-0 flex-1 break-words text-[15px] leading-snug text-neutral-700 dark:text-neutral-300 ${TONE[event.kind] ?? ""}`}>
        <Summary summary={event.summary} />
      </p>
      {(event.cost_usd_estimate != null || event.duration_ms != null) && (
        <span className="mt-0.5 shrink-0 text-right text-xs tabular-nums text-neutral-500 dark:text-neutral-400">
          {event.duration_ms != null && formatDuration(event.duration_ms)}
          {event.cost_usd_estimate != null && event.cost_usd_estimate > 0 && (
            <span className="block">{formatCost(event.cost_usd_estimate)}</span>
          )}
        </span>
      )}
    </li>
  );
}

function StepBadge({ step, index }: { step: Step; index: number }) {
  if (step.status === "running") {
    return (
      <span className="flex size-7 shrink-0 items-center justify-center rounded-full bg-blue-50 dark:bg-blue-950">
        <Spinner className="size-4" />
      </span>
    );
  }
  if (step.status === "error") {
    return (
      <span className="flex size-7 shrink-0 items-center justify-center rounded-full bg-red-100 text-red-700 dark:bg-red-950 dark:text-red-300">
        <ErrorIcon className="size-4" />
      </span>
    );
  }
  if (step.status === "done") {
    return (
      <span className="flex size-7 shrink-0 items-center justify-center rounded-full bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300">
        <CheckIcon className="size-4" />
      </span>
    );
  }
  return (
    <span className="flex size-7 shrink-0 items-center justify-center rounded-full bg-neutral-100 text-xs font-semibold text-neutral-600 dark:bg-neutral-800 dark:text-neutral-300">
      {index + 1}
    </span>
  );
}

function StepItem({ step, index, last }: { step: Step; index: number; last: boolean }) {
  const { label, hint } = nodeInfo(step.node);
  return (
    <li className="relative flex gap-3">
      {!last && <span className="absolute bottom-0 left-3.5 top-8 w-px bg-neutral-200 dark:bg-neutral-800" aria-hidden />}
      <StepBadge step={step} index={index} />
      <div className="min-w-0 flex-1 pb-4">
        <div className="flex min-h-7 items-center gap-2">
          <h3 className="min-w-0 flex-1 text-base font-semibold leading-tight">{label}</h3>
          {(step.durationMs != null || step.costUsd > 0) && (
            <span className="shrink-0 text-xs tabular-nums text-neutral-500 dark:text-neutral-400">
              {step.durationMs != null && formatDuration(step.durationMs)}
              {step.durationMs != null && step.costUsd > 0 && " · "}
              {step.costUsd > 0 && formatCost(step.costUsd)}
            </span>
          )}
        </div>
        {hint && <p className="-mt-0.5 text-xs text-neutral-500 dark:text-neutral-400">{hint}</p>}
        {step.events.length > 0 && (
          <ul className="mt-1">
            {step.events.map((event) => (
              <EventRow key={event.seq} event={event} />
            ))}
          </ul>
        )}
      </div>
    </li>
  );
}

/** Re-render every second while `active`, for the elapsed-time counter. */
function useNow(active: boolean): number | null {
  const [now, setNow] = useState<number | null>(null);
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [active]);
  return active ? now : null;
}

type Props = {
  events: TraceEvent[];
  working: boolean;
};

/** The live trace: every step the agent takes, grouped by graph node, with time and AI cost. */
export function TracePanel({ events, working }: Props) {
  const now = useNow(working);
  const steps = groupSteps(events, working);
  const cost = totalCost(events);
  const elapsed = elapsedMs(events, now);

  return (
    <section className="rounded-2xl border border-neutral-200 bg-white p-4 dark:border-neutral-800 dark:bg-neutral-900">
      <div className="mb-3 flex flex-wrap items-center gap-x-3 gap-y-1">
        <h2 className="text-base font-semibold">{working ? "The agent at work" : "What the agent did"}</h2>
        <div className="ml-auto flex items-center gap-3 text-sm tabular-nums text-neutral-600 dark:text-neutral-400">
          {elapsed != null && (
            <span className="flex items-center gap-1" title="Time since the scan started">
              <ClockIcon className="size-4" />
              {formatDuration(elapsed)}
            </span>
          )}
          {cost > 0 && (
            <span className="flex items-center gap-1" title="Estimated Claude cost of this scan so far">
              <CoinIcon className="size-4" />
              {formatCost(cost)}
            </span>
          )}
        </div>
      </div>

      {steps.length === 0 ? (
        <p className="flex items-center gap-2 text-[15px] text-neutral-500 dark:text-neutral-400">
          {working ? <Spinner /> : null}
          {working ? "Starting the scan…" : "No steps recorded for this scan."}
        </p>
      ) : (
        <ol aria-live="polite" aria-relevant="additions">
          {steps.map((step, i) => (
            <StepItem key={step.key} step={step} index={i} last={i === steps.length - 1} />
          ))}
        </ol>
      )}
    </section>
  );
}

export function TraceSkeleton() {
  return (
    <section className="animate-pulse rounded-2xl border border-neutral-200 p-4 dark:border-neutral-800" aria-busy>
      <div className="mb-4 h-5 w-44 rounded bg-neutral-200 dark:bg-neutral-800" />
      {[0, 1, 2].map((i) => (
        <div key={i} className="mb-4 flex gap-3">
          <div className="size-7 rounded-full bg-neutral-200 dark:bg-neutral-800" />
          <div className="flex-1 space-y-2">
            <div className="h-4 w-1/2 rounded bg-neutral-200 dark:bg-neutral-800" />
            <div className="h-3 w-full rounded bg-neutral-100 dark:bg-neutral-800" />
          </div>
        </div>
      ))}
    </section>
  );
}
