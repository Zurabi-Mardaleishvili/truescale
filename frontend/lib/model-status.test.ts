import { describe, expect, it } from "vitest";
import { MODEL_POLL_MS, SCAN_POLL_MS, modelPending, modelStatusLine, pollIntervalMs, shownFor } from "./model-status";
import type { ModelStatus, ScanStatus, ScanView } from "./types";

function view(
  status: ScanStatus,
  model_status: ModelStatus | null = null,
  extra: Partial<ScanView> = {},
): ScanView {
  return {
    scan_id: "abc",
    status,
    domain: "shop.test",
    confirmed: status === "done",
    fitbox_url: status === "done" ? "https://storage.test/fitboxes/abc.glb" : null,
    model_url: model_status === "ready" ? "https://storage.test/models/abc.glb" : null,
    model_status,
    model_error: null,
    trace: [],
    dims: null,
    missing: [],
    confidence: null,
    evidence: [],
    images: [],
    name: null,
    ...extra,
  } as ScanView;
}

describe("polling", () => {
  it("polls every 2 s before the first answer and while the Fit Box is built", () => {
    expect(pollIntervalMs(null)).toBe(SCAN_POLL_MS);
    expect(pollIntervalMs(view("running"))).toBe(2000);
  });

  it.each(["queued", "generating"] as const)("polls every 5 s while the 3D model is %s", (status) => {
    expect(pollIntervalMs(view("done", status))).toBe(MODEL_POLL_MS);
    expect(MODEL_POLL_MS).toBe(5000);
    expect(modelPending(view("done", status))).toBe(true);
  });

  it.each(["ready", "failed", "skipped", null] as const)("stops once the 3D model is %s", (status) => {
    expect(pollIntervalMs(view("done", status))).toBeNull();
  });

  it("stops for scans that aren't building anything", () => {
    expect(pollIntervalMs(view("awaiting_confirmation"))).toBeNull();
    expect(pollIntervalMs(view("failed"))).toBeNull();
  });
});

describe("what the viewer shows", () => {
  it("shows the Fit Box until the 3D model is ready", () => {
    expect(shownFor(view("done", "generating"), null)).toBe("fitbox");
  });

  it("switches to the 3D model by itself when it's ready", () => {
    expect(shownFor(view("done", "ready"), null)).toBe("model");
  });

  it("keeps the visitor's choice", () => {
    expect(shownFor(view("done", "ready"), "fitbox")).toBe("fitbox");
    expect(shownFor(view("done", "ready"), "model")).toBe("model");
  });

  it("falls back to the Fit Box when there's no model to show", () => {
    expect(shownFor(view("done", "failed"), "model")).toBe("fitbox");
  });
});

describe("the status line", () => {
  it("says the model is on its way", () => {
    expect(modelStatusLine(view("done", "queued"))).toEqual({
      tone: "progress",
      text: "Building the 3D model, usually about a minute",
    });
    expect(modelStatusLine(view("done", "generating"))?.tone).toBe("progress");
  });

  it.each(["failed", "skipped"] as const)("gives the reason in one line when %s", (status) => {
    const line = modelStatusLine(view("done", status, { model_error: "Hugging Face GPU quota used up for today" }));
    expect(line).toEqual({ tone: "problem", text: "3D model unavailable: Hugging Face GPU quota used up for today" });
  });

  it("says nothing when ready, when the feature is off, or before the Fit Box is done", () => {
    expect(modelStatusLine(view("done", "ready"))).toBeNull();
    expect(modelStatusLine(view("done", null))).toBeNull();
    expect(modelStatusLine(view("running", "queued"))).toBeNull();
  });
});
