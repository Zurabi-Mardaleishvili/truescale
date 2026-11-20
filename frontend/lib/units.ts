// The backend stores millimetres; people read and type centimetres.

import type { DimField, Dims, Shape } from "@/lib/types";

export const MAX_CM = 5000; // 50 m, the backend's limit

export const SHAPE_FIELDS: Record<Shape, DimField[]> = {
  box: ["length_mm", "width_mm", "height_mm"],
  cylinder: ["diameter_mm", "height_mm"],
};

export const FIELD_LABELS: Record<DimField, string> = {
  length_mm: "Length",
  width_mm: "Width",
  height_mm: "Height",
  diameter_mm: "Diameter",
};

/** 425 → "42.5", 1700 → "170" (tenth-of-a-centimetre precision). */
export function mmToCmText(mm: number): string {
  return String(Math.round(mm) / 10);
}

/** "42,5" or "42.5" → 425 mm; null if it isn't a usable length. */
export function cmTextToMm(text: string): number | null {
  const cm = Number(text.trim().replace(",", "."));
  if (!text.trim() || !Number.isFinite(cm) || cm <= 0 || cm > MAX_CM) return null;
  return Math.round(cm * 100) / 10; // mm, rounded to 0.1 mm
}

/** "60 × 42.5 × 170 cm" (L × W × H) or "⌀ 20 × 11 cm". */
export function describeDims(dims: Dims): string {
  const cm = (field: DimField) => (dims[field] != null ? mmToCmText(dims[field]!) : "?");
  if (dims.shape === "cylinder") return `⌀ ${cm("diameter_mm")} × ${cm("height_mm")} cm`;
  return `${cm("length_mm")} × ${cm("width_mm")} × ${cm("height_mm")} cm`;
}
