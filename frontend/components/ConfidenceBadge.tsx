import type { ConfidenceLevel } from "@/lib/types";

const LEVELS: Record<ConfidenceLevel, { label: string; cls: string; dot: string }> = {
  high: {
    label: "High confidence",
    cls: "bg-emerald-50 text-emerald-800 ring-emerald-200 dark:bg-emerald-950 dark:text-emerald-300 dark:ring-emerald-900",
    dot: "bg-emerald-500",
  },
  medium: {
    label: "Medium confidence",
    cls: "bg-amber-50 text-amber-900 ring-amber-200 dark:bg-amber-950 dark:text-amber-200 dark:ring-amber-900",
    dot: "bg-amber-500",
  },
  low: {
    label: "Low confidence",
    cls: "bg-red-50 text-red-800 ring-red-200 dark:bg-red-950 dark:text-red-300 dark:ring-red-900",
    dot: "bg-red-500",
  },
};

/** The verifier's level; older scans without one fall back to the same thresholds (0.85, 0.60). */
export function confidenceLevel(level: ConfidenceLevel | null | undefined, value: number | null): ConfidenceLevel | null {
  if (level) return level;
  if (value == null) return null;
  return value >= 0.85 ? "high" : value >= 0.6 ? "medium" : "low";
}

export function ConfidenceBadge({ level, value }: { level: ConfidenceLevel | null | undefined; value: number | null }) {
  const shown = confidenceLevel(level, value);
  if (!shown) return null;
  const { label, cls, dot } = LEVELS[shown];
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-semibold ring-1 ring-inset ${cls}`}
      title={value != null ? `Computed confidence ${Math.round(value * 100)}%` : undefined}
    >
      <span className={`size-2 rounded-full ${dot}`} aria-hidden />
      {label}
      {value != null && <span className="font-normal tabular-nums opacity-80">{Math.round(value * 100)}%</span>}
    </span>
  );
}
