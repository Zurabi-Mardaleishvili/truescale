"use client";

import { useState } from "react";
import { AccessCodeField, saveTypedCode } from "@/components/AccessCodeField";
import { ConfidenceBadge } from "@/components/ConfidenceBadge";
import { EvidencePanel, ProductPhotos, packedWarnings, sourceOptions } from "@/components/EvidencePanel";
import { BoxIcon, CylinderIcon, RetryIcon, Spinner, WarningIcon } from "@/components/Icons";
import type { ConfirmBody, ConfirmRequest, DimField, Dims, Recalled, Shape, SizeOption } from "@/lib/types";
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

function recalledText(recalled: Recalled): string {
  const date = new Date(recalled.confirmed_at).toLocaleDateString(undefined, {
    day: "numeric",
    month: "long",
    year: "numeric",
  });
  const what = recalled.match === "url" ? "this page" : "this model";
  return `This size was confirmed for ${what} on ${date}. Check it, or measure again from the store.`;
}

function Note({ tone, children }: { tone: "amber" | "blue"; children: React.ReactNode }) {
  const cls =
    tone === "amber"
      ? "bg-amber-50 text-amber-900 dark:bg-amber-950 dark:text-amber-200"
      : "bg-blue-50 text-blue-900 dark:bg-blue-950 dark:text-blue-200";
  return (
    <div role="note" className={`flex gap-2 rounded-xl px-3 py-2.5 text-sm ${cls}`}>
      <WarningIcon className="mt-0.5 size-4 shrink-0" />
      <div className="min-w-0">{children}</div>
    </div>
  );
}

const AXIS_NAMES: Record<string, string> = { width: "width", depth: "depth", height: "height", length: "length", diameter: "diameter" };

/** Shows what was found and lets the user confirm or correct it, in centimetres. */
export function ConfirmForm({ request, busy, error, onConfirm, onRescan }: Props) {
  const [shape, setShape] = useState<Shape>(request.dims?.shape ?? "box");
  const [values, setValues] = useState(() => prefill(request.dims));
  const [invalid, setInvalid] = useState<DimField[]>([]);
  const [code, setCode] = useState("");

  const fields = SHAPE_FIELDS[shape];
  const foundSomething = request.dims != null && Object.keys(request.dims).some((k) => k !== "shape");
  const missingFields = new Set(request.missing);
  const uncertainMatch = request.evidence.some((item) => item.match === "uncertain");
  const unconfirmed = foundSomething ? [] : sourceOptions(request.evidence);
  const sizeOptions = request.size_options ?? [];
  const packed = packedWarnings(request.evidence);
  const packedAxes = [...new Set(packed.map((item) => AXIS_NAMES[item.axis] ?? item.axis))];

  function pickSize(option: Pick<SizeOption, "dims">) {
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
    <form
      onSubmit={submit}
      aria-busy={busy}
      className="space-y-5 rounded-2xl border border-neutral-200 bg-white p-4 shadow-sm dark:border-neutral-800 dark:bg-neutral-900"
    >
      <div>
        <div className="flex flex-wrap items-center gap-2">
          <ConfidenceBadge level={request.confidence_level} value={request.confidence} />
          {request.recalled && onRescan && (
            <button
              type="button"
              onClick={onRescan}
              disabled={busy}
              className="inline-flex items-center gap-1 text-sm font-medium text-blue-700 underline underline-offset-2 disabled:opacity-60 dark:text-blue-300"
            >
              <RetryIcon className="size-3.5" />
              Measure again
            </button>
          )}
        </div>
        <h2 className="mt-2 text-xl font-semibold leading-snug">{request.name ?? "Check the dimensions"}</h2>
        <p className="mt-1 text-[15px] text-neutral-600 dark:text-neutral-400">
          {request.recalled
            ? recalledText(request.recalled)
            : foundSomething
              ? missingFields.size > 0
                ? "We found part of the size. Fill in the rest, then build the Fit Box."
                : "Here's the size we found. Correct anything that looks wrong."
              : "We couldn't find the size. Enter it from the listing or a tape measure."}
        </p>
      </div>

      <ProductPhotos images={request.images} name={request.name} />

      {packed.length > 0 && (
        <Note tone="amber">
          <p className="font-semibold">This may be the packed size</p>
          <p className="mt-0.5">
            The source mentions a box or package next to the {packedAxes.join(" and ")}. Check that these are the
            assembled product&apos;s dimensions.
          </p>
        </Note>
      )}

      {unconfirmed.length > 0 && (
        <Note tone="amber">
          <p>
            We found {unconfirmed.length === 1 ? "a size" : "sizes"} online, but couldn&apos;t confirm{" "}
            {unconfirmed.length === 1 ? "it's" : "they're"} for this exact product, so we didn&apos;t fill{" "}
            {unconfirmed.length === 1 ? "it" : "them"} in. Tap one to use it, then check the numbers:
          </p>
          <ul className="mt-2 space-y-1.5">
            {unconfirmed.map((option, i) => (
              <li key={`${option.domain}-${i}`}>
                <button
                  type="button"
                  onClick={() => pickSize(option)}
                  title={option.quote}
                  className="w-full rounded-lg border border-amber-200 bg-white px-3 py-2.5 text-left text-neutral-900 hover:border-amber-500 dark:border-amber-900 dark:bg-neutral-950 dark:text-neutral-100"
                >
                  <span className="tabular-nums font-medium">{sizeText(option.dims)}</span>
                  <span className="mt-0.5 block text-xs text-neutral-600 dark:text-neutral-400">
                    {option.domain} · {option.label}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </Note>
      )}

      {uncertainMatch && unconfirmed.length === 0 && (
        <Note tone="amber">
          We found a size online, but we&apos;re not sure it&apos;s for this exact product, so we didn&apos;t fill it in.
          Check it under &ldquo;Where the numbers came from&rdquo;.
        </Note>
      )}

      {sizeOptions.length > 1 && (
        <Note tone="blue">
          <p>This page lists a different size for each variant. Pick yours:</p>
          <ul className="mt-2 space-y-1.5">
            {sizeOptions.map((option, i) => (
              <li key={`${option.label ?? "size"}-${i}`}>
                <button
                  type="button"
                  onClick={() => pickSize(option)}
                  className="w-full rounded-lg border border-blue-200 bg-white px-3 py-2.5 text-left text-neutral-900 hover:border-blue-500 dark:border-blue-900 dark:bg-neutral-950 dark:text-neutral-100"
                >
                  <span className="font-medium">{option.label ?? `Size ${i + 1}`}</span>{" "}
                  <span className="tabular-nums">{sizeText(option.dims)}</span>
                </button>
              </li>
            ))}
          </ul>
        </Note>
      )}

      <fieldset>
        <legend className="text-sm font-medium">Shape</legend>
        <div className="mt-1.5 grid grid-cols-2 gap-1 rounded-xl bg-neutral-100 p-1 dark:bg-neutral-800" role="radiogroup">
          {(["box", "cylinder"] as const).map((option) => {
            const Icon = option === "box" ? BoxIcon : CylinderIcon;
            return (
              <button
                key={option}
                type="button"
                role="radio"
                aria-checked={shape === option}
                onClick={() => {
                  setShape(option);
                  setInvalid([]);
                }}
                className={`flex items-center justify-center gap-2 rounded-lg px-4 py-2.5 text-[15px] font-medium transition-colors ${
                  shape === option
                    ? "bg-white text-blue-700 shadow-sm dark:bg-neutral-950 dark:text-blue-300"
                    : "text-neutral-600 hover:text-neutral-900 dark:text-neutral-400 dark:hover:text-neutral-100"
                }`}
              >
                <Icon className="size-5" />
                {option === "box" ? "Box" : "Round"}
              </button>
            );
          })}
        </div>
      </fieldset>

      <div className={`grid gap-3 ${fields.length === 3 ? "grid-cols-3" : "grid-cols-2"}`}>
        {fields.map((field) => {
          const notFound = missingFields.has(field) && !values[field];
          const isInvalid = invalid.includes(field);
          return (
            <label key={field} className="block min-w-0">
              <span className="text-sm font-medium text-neutral-700 dark:text-neutral-300">{FIELD_LABELS[field]}</span>
              <div className="relative mt-1">
                <input
                  inputMode="decimal"
                  autoComplete="off"
                  value={values[field]}
                  placeholder="–"
                  onChange={(e) => setValues((v) => ({ ...v, [field]: e.target.value }))}
                  aria-invalid={isInvalid}
                  className={`block w-full rounded-xl border-2 bg-white py-3 pl-3 pr-9 text-2xl font-semibold tabular-nums outline-none focus:border-blue-500 focus:ring-4 focus:ring-blue-500/20 dark:bg-neutral-950 ${
                    isInvalid
                      ? "border-red-500"
                      : notFound
                        ? "border-amber-400 dark:border-amber-500"
                        : "border-neutral-200 dark:border-neutral-700"
                  }`}
                />
                <span className="pointer-events-none absolute inset-y-0 right-3 flex items-center text-sm font-medium text-neutral-500">
                  cm
                </span>
              </div>
              {isInvalid ? (
                <span className="mt-1 block text-xs text-red-600 dark:text-red-400">0–{MAX_CM} cm</span>
              ) : notFound ? (
                <span className="mt-1 block text-xs text-amber-700 dark:text-amber-400">Not found</span>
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
        className="flex w-full items-center justify-center gap-2 rounded-xl bg-blue-600 px-4 py-4 text-lg font-semibold text-white shadow-sm hover:bg-blue-700 disabled:opacity-70"
      >
        {busy && <Spinner className="size-5" tone="white" />}
        {busy ? "Building your Fit Box…" : error ? "Try again" : "Build my Fit Box"}
      </button>

      <section className="border-t border-neutral-100 pt-4 dark:border-neutral-800">
        <h3 className="mb-3 text-base font-semibold">Where the numbers came from</h3>
        <EvidencePanel
          evidence={request.evidence}
          emptyText="We didn't find any dimensions for this product, so there's nothing to show here."
        />
      </section>
    </form>
  );
}
