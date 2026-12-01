// Shapes of the backend's scan API (agent-service/app/api/runs.py). Millimetres.

export type Shape = "box" | "cylinder";

export type DimField = "length_mm" | "width_mm" | "height_mm" | "diameter_mm";

export type Dims = Partial<Record<DimField, number>> & { shape?: Shape };

export type Evidence = {
  axis: string;
  value_mm: number;
  method: string;
  field: string;
  evidence: string;
  source_url: string;
  chosen?: boolean; // this value is in the found dimensions
  packed?: boolean; // packed-size words sit next to it
  min_mm?: number; // the lower end of a range ("120-150 cm")
  unit?: string; // research: the unit the source wrote the numbers in
  match?: "exact" | "likely" | "uncertain"; // research: is the source about this exact product?
  source_kind?: "manufacturer_document" | "manufacturer_page" | "retailer_page" | "store_page" | "diagram" | "other"; // research
  page_url?: string; // diagram: the page the drawing is on (source_url is the image)
  rejected?: string; // the verifier dropped it, and why
  warning?: string; // the verifier's warning (e.g. may be the packed size)
  note?: string; // e.g. "with the door: 525 mm" next to an appliance's body depth
  to_check?: boolean; // not used, but may be right: the confirm form offers it to the user
};

export type ConfidenceLevel = "high" | "medium" | "low";

/** A size someone confirmed before for the same page ("url") or the same model number ("identifier"). */
export type Recalled = {
  confirmed_at: string; // ISO date-time
  match: "url" | "identifier";
};

/** One size a page lists for one of its variants (when none is tied to the selected variant). */
export type SizeOption = {
  label: string | null; // the variant it's listed for, e.g. "Full/Queen"
  dims: Dims;
  evidence: string;
};

export type TraceKind =
  | "node_start"
  | "tool_call"
  | "tool_result"
  | "decision"
  | "retry"
  | "warning"
  | "error"
  | "node_end";

export type TraceEvent = {
  seq: number;
  ts: string;
  node: string;
  kind: TraceKind;
  summary: string;
  duration_ms?: number;
  // Claude use of this step: only in the live stream (POST responses), never in GET /scans/{id}.
  input_tokens?: number;
  output_tokens?: number;
  cost_usd_estimate?: number;
};

/** What the confirm form needs: the interrupt payload, or the GET view while awaiting. */
export type ConfirmRequest = {
  dims: Dims | null;
  missing: string[]; // e.g. ["height_mm"], or ["shape"] when the shape is unknown
  confidence: number | null;
  confidence_level?: ConfidenceLevel | null; // computed by the verifier from the score
  evidence: Evidence[];
  size_options?: SizeOption[]; // several sizes for different variants: the user picks one
  images: string[];
  name: string | null;
  recalled?: Recalled | null; // the size is a confirmed result reused from an earlier scan
};

export type ScanStatus = "running" | "awaiting_confirmation" | "done" | "failed";

/** The automatic 3D model, built after the Fit Box (null: the feature was off for this scan). */
export type ModelStatus = "queued" | "generating" | "ready" | "failed" | "skipped";

/** GET /scans/{id} */
export type ScanView = ConfirmRequest & {
  scan_id: string;
  status: ScanStatus;
  domain: string;
  confirmed: boolean;
  fitbox_url: string | null;
  model_url: string | null;
  model_status: ModelStatus | null;
  model_error: string | null; // one line: why there's no 3D model (failed or skipped)
  trace: TraceEvent[];
  demo_slug?: string; // only on a replayed demo scan (lib/demo.ts)
};

/** One NDJSON line of POST /scans or POST /scans/{id}/confirm. */
export type StreamEvent =
  | { type: "scan"; scan_id: string; status: ScanStatus }
  | ({ type: "trace"; scan_id: string } & TraceEvent)
  | ({ type: "awaiting_confirmation"; scan_id: string } & ConfirmRequest)
  | { type: "done"; scan_id: string; fitbox_url: string; result_path: string }
  | { type: "error"; scan_id: string; message: string };

export type ConfirmBody = {
  shape: Shape;
  dims: Partial<Record<DimField, number>>;
};
