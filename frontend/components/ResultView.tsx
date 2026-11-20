"use client";

import Link from "next/link";
import { useState } from "react";
import { EvidencePanel } from "@/components/EvidencePanel";
import { ModelViewer } from "@/components/ModelViewer";
import { PageQrCode } from "@/components/QrCode";
import { useScanPolling } from "@/lib/scans";
import type { ScanView } from "@/lib/types";
import { FIELD_LABELS, SHAPE_FIELDS, describeDims, mmToCmText } from "@/lib/units";

type Shown = "fitbox" | "model";

function DimensionList({ view }: { view: ScanView }) {
  const shape = view.dims?.shape ?? "box";
  return (
    <dl className="grid grid-cols-3 gap-2">
      {SHAPE_FIELDS[shape].map((field) => (
        <div key={field} className="rounded-xl bg-neutral-100 px-3 py-2 dark:bg-neutral-800">
          <dt className="text-xs text-neutral-500 dark:text-neutral-400">{FIELD_LABELS[field]}</dt>
          <dd className="text-lg font-semibold tabular-nums">
            {view.dims?.[field] != null ? `${mmToCmText(view.dims[field]!)} cm` : "–"}
          </dd>
        </div>
      ))}
    </dl>
  );
}

/** /r/[id]: the Fit Box in 3D and AR, its dimensions, the evidence and a QR code. */
export function ResultView({ id }: { id: string }) {
  const [view, setView] = useState<ScanView | null>(null);
  const [error, setError] = useState<{ message: string; fatal: boolean } | null>(null);
  const [shown, setShown] = useState<Shown>("fitbox");

  // Poll only while a confirmation is still building the Fit Box.
  useScanPolling(
    id,
    !error?.fatal && (view === null || view.status === "running"),
    (v) => {
      setError(null);
      setView(v);
    },
    (message, fatal) => setError({ message, fatal }),
  );

  if (error && !view) {
    return (
      <div role="alert" className="rounded-2xl bg-red-50 p-4 text-sm text-red-800 dark:bg-red-950 dark:text-red-200">
        <p>{error.message}</p>
        {!error.fatal && <p className="mt-1">Retrying…</p>}
      </div>
    );
  }
  if (!view) return <ResultSkeleton />;

  if (view.status !== "done" || !view.fitbox_url) {
    const message =
      view.status === "failed"
        ? "This scan didn't finish."
        : view.status === "awaiting_confirmation"
          ? "This scan is waiting for its dimensions to be confirmed."
          : "The Fit Box is still being built…";
    return (
      <div className="rounded-2xl border border-neutral-200 p-4 text-sm dark:border-neutral-800">
        <p>{message}</p>
        {view.status === "awaiting_confirmation" && (
          <Link href={`/scan/${encodeURIComponent(id)}`} className="mt-2 inline-block font-semibold text-blue-600 underline">
            Confirm the dimensions
          </Link>
        )}
      </div>
    );
  }

  const src = shown === "model" && view.model_url ? view.model_url : view.fitbox_url;
  const title = view.name ?? "Your product";

  return (
    <div className="grid gap-6 md:grid-cols-2 md:items-start">
      <div className="space-y-3">
        <ModelViewer src={src} alt={`${title}, shown at real size`} />
        {view.model_url && (
          <div className="grid grid-cols-2 gap-2 text-sm" role="radiogroup" aria-label="What to show">
            {(["fitbox", "model"] as const).map((option) => (
              <button
                key={option}
                type="button"
                role="radio"
                aria-checked={shown === option}
                onClick={() => setShown(option)}
                className={`rounded-xl border px-3 py-2 font-medium ${
                  shown === option
                    ? "border-blue-600 bg-blue-50 text-blue-700 dark:border-blue-400 dark:bg-blue-950 dark:text-blue-300"
                    : "border-neutral-300 dark:border-neutral-700"
                }`}
              >
                {option === "fitbox" ? "Fit Box" : "3D model"}
              </button>
            ))}
          </div>
        )}
        <p className="text-xs text-neutral-500 dark:text-neutral-400">
          Drag to turn it. On your phone, tap <span className="font-medium">View in your room</span> and point the camera at
          the floor: the box is the product&apos;s real size.
        </p>
      </div>

      <div className="space-y-5">
        <div>
          <p className="text-xs font-medium uppercase tracking-wide text-neutral-500 dark:text-neutral-400">{view.domain}</p>
          <h1 className="mt-1 text-xl font-semibold leading-snug">{title}</h1>
          {view.dims && <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-400">{describeDims(view.dims)}</p>}
        </div>

        <DimensionList view={view} />

        <div className="hidden md:block">
          <PageQrCode />
        </div>

        <section>
          <h2 className="mb-2 text-sm font-semibold">What the store page said</h2>
          <EvidencePanel evidence={view.evidence} />
        </section>

        <Link
          href="/"
          className="block rounded-xl border border-neutral-300 px-4 py-3 text-center text-sm font-semibold dark:border-neutral-700"
        >
          Check another product
        </Link>
      </div>
    </div>
  );
}

export function ResultSkeleton() {
  return (
    <div className="grid animate-pulse gap-6 md:grid-cols-2">
      <div className="aspect-square w-full rounded-2xl bg-neutral-100 dark:bg-neutral-800" />
      <div className="space-y-3">
        <div className="h-6 w-2/3 rounded bg-neutral-200 dark:bg-neutral-800" />
        <div className="h-16 w-full rounded-xl bg-neutral-100 dark:bg-neutral-800" />
      </div>
    </div>
  );
}
