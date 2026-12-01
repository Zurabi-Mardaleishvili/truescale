// Every backend call goes through apiFetch: it adds the ngrok header, the
// access code the user typed (kept in sessionStorage, never in the build) and,
// in replay mode, x-demo-replay (lib/demo.ts).

import { isReplayOn } from "@/lib/demo";

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8765";
const ACCESS_CODE_KEY = "truescale.accessCode";
const ACCESS_CODE_EVENT = "truescale:access-code";

// --- access code ---------------------------------------------------------------

export function getAccessCode(): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.sessionStorage.getItem(ACCESS_CODE_KEY);
  } catch {
    return null; // storage blocked (private mode, strict settings)
  }
}

export function setAccessCode(code: string | null): void {
  try {
    if (code) window.sessionStorage.setItem(ACCESS_CODE_KEY, code);
    else window.sessionStorage.removeItem(ACCESS_CODE_KEY);
  } catch {
    // Storage blocked: the code then lasts only until the next request fails.
  }
  window.dispatchEvent(new Event(ACCESS_CODE_EVENT));
}

/** For useSyncExternalStore: re-render when the code changes (in this tab). */
export function subscribeAccessCode(onChange: () => void): () => void {
  window.addEventListener(ACCESS_CODE_EVENT, onChange);
  return () => window.removeEventListener(ACCESS_CODE_EVENT, onChange);
}

// --- requests ------------------------------------------------------------------

export function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  headers.set("ngrok-skip-browser-warning", "true");
  const code = getAccessCode();
  if (code) headers.set("x-access-code", code);
  if (isReplayOn()) headers.set("x-demo-replay", "1");
  return fetch(`${API_URL}${path}`, { ...init, headers });
}

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

/** A user-facing message for a failed response; a 403 also forgets the stored code. */
export async function errorFrom(response: Response): Promise<ApiError> {
  if (response.status === 403) {
    setAccessCode(null);
    return new ApiError(403, "That access code didn't work. Enter it again.");
  }
  if (response.status === 429) {
    return new ApiError(429, "Too many requests from this network. Wait a minute and try again.");
  }
  let detail = "";
  try {
    const body = await response.json();
    if (typeof body?.detail === "string") detail = body.detail;
  } catch {
    // not JSON
  }
  return new ApiError(response.status, detail || `The server answered ${response.status}.`);
}

export function networkErrorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof DOMException && error.name === "AbortError") return "Cancelled.";
  return "Can't reach the TrueScale server. Check your connection and try again.";
}
