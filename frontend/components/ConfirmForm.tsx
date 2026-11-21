"use client";

import { useState } from "react";
import { AccessCodeField, saveTypedCode } from "@/components/AccessCodeField";
import { EvidencePanel, ProductPhotos } from "@/components/EvidencePanel";
import type { ConfidenceLevel, ConfirmBody, ConfirmRequest, DimField, Dims, Recalled, Shape, SizeOption } from "@/lib/types";
import { FIELD_LABELS, MAX_CM, SHAPE_FIELDS, cmTextToMm, mmToCmText } from "@/lib/units";

type Props = {
  request: ConfirmRequest;
  busy: boolean;
  error: string | null;
  onConfirm: (body: ConfirmBody) => void;
  onRescan?: () => void; // measure again without the confirmed result (only when the pasted link is known)
};

const ALL_FIELDS: DimField[] = ["length_mm", "width_mm", "height_mm", "diameter_mm"];

function prefill(dims: Dims | null): Record<DimField, string> {
  const values = {} as Record<DimField, string>;
  for (const field of ALL_FIELDS) {
    const mm = dims?.[field];
    values[field] = mm != null ? mmToCmText(mm) : "";
  }
  return values;
}

function sizeText(dims: Dims): string {
  const cm = (mm: number | undefined) => (mm == null ? "?" : mmToCmText(mm));
  return dims.shape === "cylinder"
    ? `⌀${cm(dims.diameter_mm)} × ${cm(dims.height_mm)} cm`
    : `${cm(dims.length_mm)} × ${cm(dims.width_mm)} × ${cm(dims.height_mm)} cm`;
}

const LEVEL_LABELS: Record<ConfidenceLevel, string> = {
  high: "High confidence",
  medium: "Medium confidence",
  low: "Low confidence",
};

/** The verifier's level; older scans without one fall back to the same thresholds. */
function confidenceLabel(level: ConfidenceLevel | null | undefined, confidence: number | null): string | null {
  if (level) return LEVEL_LABELS[level];
  if (confidence == null) return null;
  return LEVEL_LABELS[confidence >= 0.85 ? "high" : confidence >= 0.6 ? "medium" : "low"];
}

function recalledText(recalled: Recalled): string {
  const date = new Date(recalled.confirmed_at).toLocaleDateString(undefined, {
    day: "numeric",
    month: "long",
    year: "numeric",
  });
  const what = recalled.match === "url" ? "this page" : "this model";
  return `This size was confirmed for ${what} on ${date}. Check it, or measure again from the store.`;
}

/** Shows what was found and lets the user confirm or correct it, in centimetres. */
export function ConfirmForm({ request, busy, error, onConfirm, onRescan }: Props) {
  const [shape, setShape] = useState<Shape>(request.dims?.shape ?? "box");
  const [values, setValues] = useState(() => prefill(request.dims));
  const [invalid, setInvalid] = useState<DimField[]>([]);
  const [code, setCode] = useState("");

  const fields = SHAPE_FIELDS[shape];
  const foundSomething = request.dims != null && Object.keys(request.dims).some((k) => k !== "shape");
  const missingFields = new Set(request.missing);
  const confidence = confidenceLabel(request.confidence_level, request.confidence);
  const uncertainMatch = request.evidence.some((item) => item.match === "uncertain");
  const sizeOptions = request.size_options ?? [];

  function pickSize(option: SizeOption) {
    setShape(option.dims.shape ?? "box");
    setValues(prefill(option.dims));
    setInvalid([]);
  }

  function submit(event: React.FormEvent) {
    event.preventDefault();
    const dims: ConfirmBody["dims"] = {};
    const bad: DimField[] = [];
    for (const field of fields) {
      const mm = cmTextToMm(values[field]);
      if (mm == null) bad.push(field);
      else dims[field] = mm;
    }
    setInvalid(bad);
    if (bad.length > 0) return;
    saveTypedCode(code);
    onConfirm({ shape, dims });
  }

  return (
    <form onSubmit={submit} className="space-y-5 rounded-2xl border border-neutral-200 bg-white p-4 dark:border-neutral-800 dark:bg-neutral-900">
      <div>
        <h2 className="text-lg font-semibold">{request.name ?? "Check the dimensions"}</h2>
        <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-400">
          {request.recalled
            ? recalledText(request.recalled)
            : foundSomething
            ? missingFields.size > 0
              ? "We found some of the size on the page. Fill in the rest, then build the Fit Box."
              : "Here's what the store lists. Correct anything that looks wrong."
            : "The page doesn't list the size. Enter it from the listing or a tape measure."}
        </p>
        {uncertainMatch && (
          <p role="note" className="mt-2 rounded-xl bg-amber-50 px-3 py-2 text-sm text-amber-800 dark:bg-amber-950 dark:text-amber-300">
            We found a size online, but we&apos;re not sure it&apos;s for this exact product, so we didn&apos;t fill it in.
            Check it under &ldquo;Where these numbers came from&rdquo; before you use it.
          </p>
        )}
        {confidence && (
          <span className="mt-2 inline-block rounded-full bg-emerald-50 px-2.5 py-0.5 text-xs font-medium text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300">
            {confidence}
          </span>
        )}
        {request.recalled && onRescan && (
          <button
            type="button"
            onClick={onRescan}
            disabled={busy}
            className="mt-2 ml-2 inline-block text-xs font-medium text-blue-600 underline underline-offset-2 disabled:opacity-60 dark:text-blue-400"
          >
            Measure again
          </button>
        )}
      </div>

      <ProductPhotos images={request.images} name={request.name} />

      {sizeOptions.length > 1 && (
        <div role="note" className="rounded-xl bg-amber-50 px-3 py-3 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-200">
          <p>This page lists a different size for each variant, and we couldn&apos;t tell which one you&apos;re looking at. Pick yours:</p>
          <ul className="mt-2 space-y-1.5">
            {sizeOptions.map((option, i) => (
              <li key={`${option.label ?? "size"}-${i}`}>
                <button
                  type="button"
                  onClick={() => pickSize(option)}
                  className="w-full rounded-lg border border-amber-300 bg-white px-3 py-2 text-left hover:border-amber-500 dark:border-amber-800 dark:bg-neutral-950"
                >
                  <span className="font-medium">{option.label ?? `Size ${i + 1}`}</span>{" "}
                  <span className="tabular-nums">{sizeText(option.dims)}</span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}

      <fieldset>
        <legend className="text-sm font-medium">Shape</legend>
        <div className="mt-1 grid grid-cols-2 gap-2" role="radiogroup">
          {(["box", "cylinder"] as const).map((option) => (
            <button
              key={option}
              type="button"
              role="radio"
              aria-checked={shape === option}
              onClick={() => {
                setShape(option);
                setInvalid([]);
              }}
              className={`rounded-xl border px-4 py-3 text-sm font-medium ${
                shape === option
                  ? "border-blue-600 bg-blue-50 text-blue-700 dark:border-blue-400 dark:bg-blue-950 dark:text-blue-300"
                  : "border-neutral-300 dark:border-neutral-700"
              }`}
            >
              {option === "box" ? "Box" : "Cylinder"}
            </button>
          ))}
        </div>
      </fieldset>

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
        {fields.map((field) => {
          const notFound = missingFields.has(field) && !values[field];
          const isInvalid = invalid.includes(field);
          return (
            <label key={field} className="block">
              <span className="text-sm font-medium">{FIELD_LABELS[field]}</span>
              <div className="relative mt-1">
                <input
                  inputMode="decimal"
                  autoComplete="off"
                  value={values[field]}
                  onChange={(e) => setValues((v) => ({ ...v, [field]: e.target.value }))}
                  aria-invalid={isInvalid}
                  className={`block w-full rounded-xl border bg-white py-3 pl-4 pr-10 text-base tabular-nums outline-none focus:ring-2 focus:ring-blue-500/30 dark:bg-neutral-950 ${
                    isInvalid
                      ? "border-red-500"
                      : notFound
                        ? "border-amber-400 dark:border-amber-500"
                        : "border-neutral-300 focus:border-blue-500 dark:border-neutral-700"
                  }`}
                />
                <span className="pointer-events-none absolute inset-y-0 right-3 flex items-center text-sm text-neutral-500">cm</span>
              </div>
              {isInvalid ? (
                <span className="mt-1 block text-xs text-red-600 dark:text-red-400">Between 0 and {MAX_CM} cm</span>
              ) : notFound ? (
                <span className="mt-1 block text-xs text-amber-700 dark:text-amber-400">Not on the page</span>
              ) : null}
            </label>
          );
        })}
      </div>

      <AccessCodeField value={code} onChange={setCode} disabled={busy} />

      {error && (
        <p role="alert" className="rounded-xl bg-red-50 px-4 py-3 text-sm text-red-700 dark:bg-red-950 dark:text-red-300">
          {error}
        </p>
      )}

      <button
        type="submit"
        disabled={busy}
        className="w-full rounded-xl bg-blue-600 px-4 py-3.5 text-base font-semibold text-white hover:bg-blue-700 disabled:opacity-60"
      >
        {busy ? "Building your Fit Box…" : "Build my Fit Box"}
      </button>

      <details className="text-sm">
        <summary className="cursor-pointer font-medium">Where these numbers came from</summary>
        <div className="mt-3">
          <EvidencePanel evidence={request.evidence} />
        </div>
      </details>
    </form>
  );
}
