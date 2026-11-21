"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useEffectEvent, useReducer, useState, useSyncExternalStore } from "react";
import { ConfirmForm } from "@/components/ConfirmForm";
import { Notice } from "@/components/Notice";
import { TracePanel } from "@/components/TracePanel";
import { ApiError, networkErrorMessage } from "@/lib/api";
import { followScan, hasLiveScan, scanUrl, startScan } from "@/lib/live-scan";
import { useScanPolling } from "@/lib/scans";
import { postStream } from "@/lib/stream";
import type { ConfirmBody, ConfirmRequest, ScanView, StreamEvent, TraceEvent } from "@/lib/types";

type Phase = "running" | "awaiting" | "confirming" | "done" | "failed";

type State = {
  phase: Phase;
  trace: TraceEvent[];
  request: ConfirmRequest | null;
  error: string | null;
  resultPath: string | null;
};

type Action =
  | { type: "event"; event: StreamEvent }
  | { type: "view"; view: ScanView }
  | { type: "confirming" }
  | { type: "confirm_failed"; message: string }
  | { type: "resync" }
  | { type: "fatal"; message: string };

const initialState: State = { phase: "running", trace: [], request: null, error: null, resultPath: null };

const noSubscription = () => () => {};

/** Add events by seq: replays, reconnects and polling may deliver one twice. */
function mergeTrace(trace: TraceEvent[], more: TraceEvent[]): TraceEvent[] {
  const bySeq = new Map(trace.map((e) => [e.seq, e]));
  for (const e of more) bySeq.set(e.seq, e);
  return [...bySeq.values()].sort((a, b) => a.seq - b.seq);
}

function traceOf(event: Extract<StreamEvent, { type: "trace" }>): TraceEvent {
  const { seq, ts, node, kind, summary, duration_ms, input_tokens, output_tokens, cost_usd_estimate } = event;
  return { seq, ts, node, kind, summary, duration_ms, input_tokens, output_tokens, cost_usd_estimate };
}

function reducer(state: State, action: Action): State {
  switch (action.type) {
    case "event": {
      const e = action.event;
      if (e.type === "trace") return { ...state, trace: mergeTrace(state.trace, [traceOf(e)]) };
      if (e.type === "awaiting_confirmation") {
        const { dims, missing, confidence, confidence_level, evidence, size_options, images, name, recalled } = e;
        return {
          ...state,
          phase: "awaiting",
          request: { dims, missing, confidence, confidence_level, evidence, size_options, images, name, recalled },
        };
      }
      if (e.type === "done") return { ...state, phase: "done", resultPath: e.result_path };
      if (e.type === "error") return { ...state, phase: "failed", error: e.message };
      return state;
    }
    case "view": {
      const v = action.view;
      const trace = mergeTrace(state.trace, v.trace);
      if (v.status === "awaiting_confirmation") {
        const { dims, missing, confidence, confidence_level, evidence, size_options, images, name, recalled } = v;
        return {
          ...state,
          trace,
          phase: "awaiting",
          request: { dims, missing, confidence, confidence_level, evidence, size_options, images, name, recalled },
        };
      }
      if (v.status === "done") return { ...state, trace, phase: "done", resultPath: `/r/${v.scan_id}` };
      if (v.status === "failed") {
        return { ...state, trace, phase: "failed", error: "This scan didn't finish. Try again, or enter the size yourself." };
      }
      return { ...state, trace };
    }
    case "confirming":
      return { ...state, phase: "confirming", error: null };
    case "confirm_failed":
      return { ...state, phase: "awaiting", error: action.message };
    case "resync":
      return { ...state, phase: "running", error: null };
    case "fatal":
      return { ...state, phase: "failed", error: action.message };
  }
}

/** /scan/[id]: the live trace, then the confirm form, then on to the result. */
export function ScanFlow({ id }: { id: string }) {
  const router = useRouter();
  const [state, dispatch] = useReducer(reducer, initialState);
  // Poll GET /scans/{id} when this tab has no live stream (a reload) or loses it.
  const [polling, setPolling] = useState(() => !hasLiveScan(id));
  const [pollError, setPollError] = useState<string | null>(null);
  // The pasted link, if this tab started the scan (null while rendering on the server).
  const pastedUrl = useSyncExternalStore(noSubscription, () => scanUrl(id), () => null);
  const [rescanning, setRescanning] = useState(false);
  const [retryKey, setRetryKey] = useState(0);

  const onLiveEvent = useEffectEvent((event: StreamEvent) => dispatch({ type: "event", event }));
  const onLiveEnd = useEffectEvent(() => {
    // The stream ended without a final line (dropped connection): the run goes on, so poll.
    if (state.phase === "running") setPolling(true);
  });

  useEffect(() => {
    const stop = followScan(id, { event: (e) => onLiveEvent(e), end: () => onLiveEnd() });
    return () => stop?.();
  }, [id]);

  useScanPolling(
    id,
    polling && state.phase === "running",
    (view) => {
      setPollError(null);
      dispatch({ type: "view", view });
    },
    (message, fatal) => (fatal ? dispatch({ type: "fatal", message }) : setPollError(message)),
    2000,
    retryKey,
  );

  useEffect(() => {
    if (state.phase === "done" && state.resultPath) router.replace(state.resultPath);
  }, [state.phase, state.resultPath, router]);

  async function confirm(body: ConfirmBody) {
    dispatch({ type: "confirming" });
    try {
      let finished = false;
      for await (const event of postStream(`/scans/${encodeURIComponent(id)}/confirm`, body)) {
        dispatch({ type: "event", event });
        if (event.type === "done" || event.type === "error") finished = true;
      }
      if (!finished) throw new Error("stream ended early");
    } catch (error) {
      if (error instanceof ApiError) {
        if (error.status === 409) {
          // Already confirmed (another tab, or a retry): catch up from the server.
          dispatch({ type: "resync" });
          setPolling(true);
        } else {
          dispatch({ type: "confirm_failed", message: error.message });
        }
      } else {
        // The connection dropped mid-build; the server finishes anyway.
        dispatch({ type: "resync" });
        setPolling(true);
      }
    }
  }

  /** A new scan of the same link: `rescan` skips confirmed results (from the confirm form). */
  async function scanAgain(rescan: boolean) {
    if (!pastedUrl) return;
    setRescanning(true);
    try {
      const newId = await startScan(pastedUrl, { rescan });
      router.push(`/scan/${encodeURIComponent(newId)}`);
    } catch (error) {
      if (state.phase === "failed") dispatch({ type: "fatal", message: networkErrorMessage(error) });
      else dispatch({ type: "confirm_failed", message: networkErrorMessage(error) });
      setRescanning(false);
    }
  }

  const working = state.phase === "running" || state.phase === "confirming";

  return (
    <div className="space-y-4">
      {(state.phase === "awaiting" || state.phase === "confirming") && state.request && (
        <ConfirmForm
          request={state.request}
          busy={state.phase === "confirming" || rescanning}
          error={state.error}
          onConfirm={confirm}
          onRescan={pastedUrl ? () => scanAgain(true) : undefined}
        />
      )}

      {state.phase === "failed" && (
        <Notice
          title="This scan didn't finish"
          message={state.error ?? "Something went wrong."}
          onRetry={pastedUrl ? () => scanAgain(false) : undefined}
          retryLabel="Scan again"
          retrying={rescanning}
          homeLink
        />
      )}

      {state.phase === "done" && (
        <p className="text-[15px] text-neutral-600 dark:text-neutral-400">
          Done. <Link href={state.resultPath ?? `/r/${id}`} className="font-medium text-blue-600 underline">Open your Fit Box</Link>
        </p>
      )}

      {pollError && working && (
        <Notice
          tone="warning"
          message={`${pollError} Trying again every few seconds.`}
          onRetry={() => {
            setPollError(null);
            setRetryKey((k) => k + 1);
          }}
          retryLabel="Retry now"
        />
      )}

      <TracePanel events={state.trace} working={working} />
    </div>
  );
}
