import { describe, expect, it } from "vitest";
import { replayFlagFromSearch, viewFiles } from "./demo";
import type { ScanView } from "./types";

function view(extra: Partial<ScanView> = {}): ScanView {
  return {
    scan_id: "demo-round-pool",
    status: "done",
    domain: "shop.test",
    confirmed: true,
    fitbox_url: "https://storage.test/fitboxes/abc.glb",
    model_url: "https://storage.test/models/abc.glb",
    model_status: "ready",
    model_error: null,
    trace: [],
    dims: null,
    missing: [],
    confidence: null,
    evidence: [],
    images: [],
    name: null,
    demo_slug: "round-pool",
    ...extra,
  };
}

describe("replayFlagFromSearch", () => {
  it("reads ?replay=1 and ?replay=0, and ignores anything else", () => {
    expect(replayFlagFromSearch("?replay=1")).toBe(true);
    expect(replayFlagFromSearch("?x=2&replay=0")).toBe(false);
    expect(replayFlagFromSearch("?replay=yes")).toBeNull();
    expect(replayFlagFromSearch("")).toBeNull();
  });
});

describe("viewFiles", () => {
  it("keeps Supabase URLs online", () => {
    expect(viewFiles(view(), false)).toEqual({
      fitbox_url: "https://storage.test/fitboxes/abc.glb",
      model_url: "https://storage.test/models/abc.glb",
    });
  });

  it("loads a replayed scan's GLBs from /demo/ offline", () => {
    expect(viewFiles(view(), true)).toEqual({ fitbox_url: "/demo/round-pool.glb", model_url: "/demo/round-pool.model.glb" });
  });

  it("has no offline model when the recording had none", () => {
    expect(viewFiles(view({ model_url: null }), true).model_url).toBeNull();
  });

  it("keeps the view's URLs offline for a scan that isn't a replay", () => {
    expect(viewFiles(view({ demo_slug: undefined }), true).fitbox_url).toBe("https://storage.test/fitboxes/abc.glb");
  });
});
