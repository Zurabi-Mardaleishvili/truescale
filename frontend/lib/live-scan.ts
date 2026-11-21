// Hands a running POST /scans stream from the paste page to /scan/[id].
//
// The paste page needs the scan id (the stream's first line) before it can
// navigate, but the rest of the stream belongs to the scan page. startScan
// keeps reading in the background and buffers every event here; the scan
// page follows the buffer (replayed first, then live). Client-side navigation
// keeps this module alive. After a reload the buffer is gone, and the scan
// page falls back to polling GET /scans/{id}: the backend finishes the run
// either way.
//
// It also remembers the link pasted for each scan (in memory and in
// sessionStorage, this tab only), so the scan page can offer a rescan; the
// backend never sends the link back.

import { networkErrorMessage } from "@/lib/api";
import { postStream } from "@/lib/stream";
import type { StreamEvent } from "@/lib/types";

type Follower = {
  event: (event: StreamEvent) => void;
  end: (error: string | null) => void;
};

type LiveScan = {
  events: StreamEvent[];
  ended: boolean;
  error: string | null;
  followers: Set<Follower>;
};

const live = new Map<string, LiveScan>();
const urls = new Map<string, string>();
const URL_KEY_PREFIX = "truescale.scanUrl.";

function rememberUrl(id: string, url: string): void {
  urls.set(id, url);
  try {
    window.sessionStorage.setItem(URL_KEY_PREFIX + id, url);
  } catch {
    // Storage blocked: the rescan option then lasts until a reload.
  }
}

/** The link pasted for a scan started in this tab, or null. */
export function scanUrl(id: string): string | null {
  const known = urls.get(id);
  if (known) return known;
  try {
    return window.sessionStorage.getItem(URL_KEY_PREFIX + id);
  } catch {
    return null;
  }
}

function push(scan: LiveScan, event: StreamEvent): void {
  scan.events.push(event);
  scan.followers.forEach((f) => f.event(event));
}

function finish(scan: LiveScan, error: string | null): void {
  scan.ended = true;
  scan.error = error;
  scan.followers.forEach((f) => f.end(error));
}

/**
 * Start a scan; resolves with its id as soon as the backend names it.
 * `rescan` measures again, ignoring confirmed results for this page or model.
 */
export function startScan(url: string, options: { rescan?: boolean } = {}): Promise<string> {
  const body = options.rescan ? { url, rescan: true } : { url };
  return new Promise<string>((resolve, reject) => {
    let scan: LiveScan | null = null;
    (async () => {
      try {
        for await (const event of postStream("/scans", body)) {
          if (scan === null) {
            if (event.type !== "scan") throw new Error("The server's stream started unexpectedly.");
            scan = { events: [], ended: false, error: null, followers: new Set() };
            live.set(event.scan_id, scan);
            rememberUrl(event.scan_id, url);
            resolve(event.scan_id);
          } else {
            push(scan, event);
          }
        }
        if (scan === null) throw new Error("The server sent an empty stream.");
        finish(scan, null);
      } catch (error) {
        if (scan === null) reject(error);
        else finish(scan, networkErrorMessage(error));
      }
    })();
  });
}

/** True if this tab started the scan and still holds its stream. */
export function hasLiveScan(id: string): boolean {
  return live.has(id);
}

/**
 * Follow a scan started in this tab: buffered events are replayed, then new
 * ones arrive live. Returns null if this tab didn't start it (e.g. after a reload).
 */
export function followScan(id: string, follower: Follower): (() => void) | null {
  const scan = live.get(id);
  if (!scan) return null;
  scan.events.forEach(follower.event);
  if (scan.ended) follower.end(scan.error);
  else scan.followers.add(follower);
  return () => scan.followers.delete(follower);
}
