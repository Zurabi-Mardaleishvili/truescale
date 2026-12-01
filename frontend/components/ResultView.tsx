"use client";

import Link from "next/link";
import { useState } from "react";
import { EvidencePanel } from "@/components/EvidencePanel";
import { BoxIcon, CheckIcon, CylinderIcon, Spinner, WarningIcon } from "@/components/Icons";
import { ModelViewer } from "@/components/ModelViewer";
import { Notice } from "@/components/Notice";
import { PageQrCode } from "@/components/QrCode";
import { viewFiles } from "@/lib/demo";
import { SCAN_POLL_MS, type Shown, modelStatusLine, pollIntervalMs, shownFor } from "@/lib/model-status";
import { useScanPolling } from "@/lib/scans";
import type { Dims, Evidence, ScanView } from "@/lib/types";
import { FIELD_LABELS, SHAPE_FIELDS, mmToCmText } from "@/lib/units";

function DimensionList({ dims }: { dims: Dims | null }) {
  const shape = dims?.shape ?? "box";
  return (
    <dl className={`grid gap-2 ${shape === "box" ? "grid-cols-3" : "grid-cols-2"}`}>
      {SHAPE_FIELDS[shape].map((field) => (
        <div key={field} className="rounded-xl bg-neutral-100 px-3 py-2.5 dark:bg-neutral-800">
          <dt className="text-xs font-medium uppercase tracking-wide text-neutral-500 dark:text-neutral-400">
            {FIELD_LABELS[field]}
          </dt>
          <dd className="mt-0.5 text-2xl font-semibold tabular-nums">
            {dims?.[field] != null ? mmToCmText(dims[field]!) : "–"}
            <span className="ml-1 text-sm font-medium text-neutral-500">cm</span>
          </dd>
        </div>
      ))}
    </dl>
  );
}

/** Did the confirmed size come from the evidence, or did the user change or type it? */
function provenance(dims: Dims | null, evidence: Evidence[]): "found" | "adjusted" | "entered" {
  const used = evidence.filter((e) => e.chosen ?? !e.rejected);
  if (used.length === 0) return "entered";
  if (!dims) return "found";
  const values = Object.entries(dims)
    .filter(([key]) => key !== "shape")
    .map(([, value]) => Number(value));
  const all = values.every((v) => used.some((e) => Math.abs(e.value_mm - v) < 1));
  return all ? "found" : "adjusted";
}

const PROVENANCE_TEXT = {
  found: "The size we found, confirmed by you.",
  adjusted: "You adjusted the size we found.",
  entered: "You entered this size yourself.",
} as const;

function ShownToggle({ shown, onChange }: { shown: Shown; onChange: (shown: Shown) => void }) {
  return (
    <div className="grid grid-cols-2 gap-1 rounded-xl bg-neutral-100 p-1 text-[15px] dark:bg-neutral-800" role="radiogroup" aria-label="What to show">
      {(["fitbox", "model"] as const).map((option) => (
        <button
          key={option}
          type="button"
          role="radio"
          aria-checked={shown === option}
          onClick={() => onChange(option)}
          className={`rounded-lg px-3 py-2 font-medium transition-colors ${
            shown === option
              ? "bg-white text-blue-700 shadow-sm dark:bg-neutral-950 dark:text-blue-300"
              : "text-neutral-600 hover:text-neutral-900 dark:text-neutral-400 dark:hover:text-neutral-100"
          }`}
        >
          {option === "fitbox" ? "Fit Box" : "3D model"}
        </button>
      ))}
    </div>
  );
}

/** "Building the 3D model…" while it's on its way; why there's none if it failed. */
function ModelStatusNote({ view }: { view: ScanView }) {
  const line = modelStatusLine(view);
  if (!line) return null;
  return (
    <p
      role="status"
      aria-live="polite"
      className="flex items-center gap-2 rounded-xl bg-neutral-100 px-3 py-2.5 text-sm text-neutral-700 dark:bg-neutral-800 dark:text-neutral-300"
    >
      {line.tone === "progress" ? (
        <Spinner className="size-4 shrink-0" />
      ) : (
        <WarningIcon className="size-4 shrink-0 text-amber-600 dark:text-amber-400" />
      )}
      {line.text}
    </p>
  );
}

function NotReady({ view, id }: { view: ScanView; id: string }) {
  if (view.status === "failed") {
    return <Notice title="This scan didn't finish" message="There's no Fit Box for it. Try the link again." homeLink />;
  }
  if (view.status === "awaiting_confirmation") {
    return (
      <div className="rounded-2xl border border-neutral-200 bg-white p-5 dark:border-neutral-800 dark:bg-neutral-900">
        <p className="text-[15px]">This scan is waiting for its dimensions to be checked.</p>
        <Link
          href={`/scan/${encodeURIComponent(id)}`}
          className="mt-3 inline-block rounded-xl bg-blue-600 px-4 py-3 text-[15px] font-semibold text-white"
        >
          Check the dimensions
        </Link>
      </div>
    );
  }
  return (
    <div className="flex items-center gap-3 rounded-2xl border border-neutral-200 bg-white p-5 text-[15px] dark:border-neutral-800 dark:bg-neutral-900">
      <Spinner className="size-5" />
      Building your Fit Box…
    </div>
  );
}

/** /r/[id]: the Fit Box in 3D and AR, its dimensions, the evidence and a QR code. */
export function ResultView({ id }: { id: string }) {
  const [view, setView] = useState<ScanView | null>(null);
  const [error, setError] = useState<{ message: string; fatal: boolean } | null>(null);
  const [choice, setChoice] = useState<Shown | null>(null); // null: follow the 3D model when it's ready
  const [arAvailable, setArAvailable] = useState<boolean | null>(null);
  const [retryKey, setRetryKey] = useState(0);

  // Poll while the Fit Box is being built (every 2 s), then while the 3D model is (every 5 s).
  const interval = pollIntervalMs(view);
  useScanPolling(
    id,
    !error?.fatal && interval !== null,
    (v) => {
      setError(null);
      setView(v);
    },
    (message, fatal) => setError({ message, fatal }),
    interval ?? SCAN_POLL_MS,
    retryKey,
  );

  if (error?.fatal) {
    return <Notice title="Fit Box not found" message={error.message} homeLink />;
  }
  if (error && !view) {
    return (
      <Notice
        title="Couldn't load this Fit Box"
        message={`${error.message} Trying again every few seconds.`}
        onRetry={() => {
          setError(null);
          setRetryKey((k) => k + 1);
        }}
        retryLabel="Retry now"
      />
    );
  }
  if (!view) return <ResultSkeleton />;
  if (view.status !== "done" || !view.fitbox_url) return <NotReady view={view} id={id} />;

  const files = viewFiles(view); // the local demo GLBs in an offline build
  const shown = shownFor(view, choice);
  const src = (shown === "model" && files.model_url ? files.model_url : files.fitbox_url) ?? view.fitbox_url;
  const title = view.name ?? "Your product";
  const how = provenance(view.dims, view.evidence);

  return (
    <div className="grid gap-6 md:grid-cols-2 md:items-start">
      <div className="space-y-3 md:sticky md:top-4">
        <ModelViewer src={src} alt={`${title}, shown at real size`} onArAvailable={setArAvailable} />
        {view.model_url && <ShownToggle shown={shown} onChange={setChoice} />}
        <ModelStatusNote view={view} />
        {arAvailable === false && (
          <p className="rounded-xl bg-neutral-100 px-3 py-2.5 text-sm text-neutral-700 md:hidden dark:bg-neutral-800 dark:text-neutral-300">
            AR doesn&apos;t work in this browser. Open this page in Safari on an iPhone or Chrome on Android to see it in
            your room.
          </p>
        )}
        <p className="text-sm text-neutral-500 dark:text-neutral-400">
          Drag to turn it. {shown === "fitbox" ? "The box is exactly the product's outer size." : "Scaled to the confirmed size."}
        </p>
        <div className="hidden md:block">
          <PageQrCode />
        </div>
      </div>

      <div className="space-y-6">
        <div>
          <p className="text-xs font-semibold uppercase tracking-wide text-neutral-500 dark:text-neutral-400">{view.domain}</p>
          <h1 className="mt-1 text-2xl font-semibold leading-snug">{title}</h1>
          <p className="mt-2 inline-flex items-center gap-1.5 text-sm text-emerald-700 dark:text-emerald-400">
            <CheckIcon className="size-4" />
            {PROVENANCE_TEXT[how]}
          </p>
        </div>

        <section aria-label="Dimensions">
          <div className="mb-2 flex items-center gap-2 text-sm font-semibold">
            {view.dims?.shape === "cylinder" ? <CylinderIcon className="size-4" /> : <BoxIcon className="size-4" />}
            {view.dims?.shape === "cylinder" ? "Round, outer size" : "Outer size"}
          </div>
          <DimensionList dims={view.dims} />
        </section>

        <section>
          <h2 className="mb-3 text-base font-semibold">Where the numbers came from</h2>
          <EvidencePanel
            evidence={view.evidence}
            emptyText="The store didn't list the size, so these are the dimensions you entered."
          />
        </section>

        <Link
          href="/"
          className="block rounded-xl border border-neutral-300 px-4 py-3 text-center text-[15px] font-semibold hover:bg-neutral-50 dark:border-neutral-700 dark:hover:bg-neutral-900"
        >
          Check another product
        </Link>
      </div>
    </div>
  );
}

export function ResultSkeleton() {
  return (
    <div className="grid animate-pulse gap-6 md:grid-cols-2" aria-busy>
      <div className="aspect-square w-full rounded-2xl bg-neutral-100 dark:bg-neutral-800" />
      <div className="space-y-3">
        <div className="h-3 w-24 rounded bg-neutral-200 dark:bg-neutral-800" />
        <div className="h-7 w-2/3 rounded bg-neutral-200 dark:bg-neutral-800" />
        <div className="grid grid-cols-3 gap-2">
          {[0, 1, 2].map((i) => (
            <div key={i} className="h-16 rounded-xl bg-neutral-100 dark:bg-neutral-800" />
          ))}
        </div>
      </div>
    </div>
  );
}
