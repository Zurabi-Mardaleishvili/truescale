"use client";

import { useEffect, useEffectEvent } from "react";
import { ApiError, apiFetch, errorFrom, networkErrorMessage } from "@/lib/api";
import type { ScanView } from "@/lib/types";

const RATE_LIMITED_DELAY_MS = 15_000;

export async function fetchScan(id: string, signal?: AbortSignal): Promise<ScanView> {
  const response = await apiFetch(`/scans/${encodeURIComponent(id)}`, { cache: "no-store", signal });
  if (!response.ok) throw await errorFrom(response);
  return (await response.json()) as ScanView;
}

/**
 * GET /scans/{id} now and then every `intervalMs` while `enabled`.
 * A 404 stops polling (fatal); other errors are reported and retried.
 * GET is limited to 60 a minute per network, so keep the interval at 2 s or more.
 * Changing `retryKey` (a "Retry now" button) starts over with an immediate request.
 */
export function useScanPolling(
  id: string,
  enabled: boolean,
  onView: (view: ScanView) => void,
  onError: (message: string, fatal: boolean) => void,
  intervalMs = 2000,
  retryKey = 0,
): void {
  const handleView = useEffectEvent(onView);
  const handleError = useEffectEvent(onError);

  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const controller = new AbortController();

    const tick = async () => {
      let delay = intervalMs;
      try {
        const view = await fetchScan(id, controller.signal);
        if (cancelled) return;
        handleView(view);
      } catch (error) {
        if (cancelled) return;
        const status = error instanceof ApiError ? error.status : 0;
        if (status === 404) {
          handleError("There's no scan with this link.", true);
          return;
        }
        if (status === 429) delay = RATE_LIMITED_DELAY_MS;
        handleError(networkErrorMessage(error), false);
      }
      if (!cancelled) timer = setTimeout(tick, delay);
    };

    tick();
    return () => {
      cancelled = true;
      clearTimeout(timer);
      controller.abort();
    };
  }, [id, enabled, intervalMs, retryKey]);
}
