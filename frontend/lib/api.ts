// Every backend call goes through apiFetch: it adds the ngrok header and,
// in replay mode, x-demo-replay (lib/demo.ts).

import { isReplayOn } from "@/lib/demo";

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8765";

export function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  headers.set("ngrok-skip-browser-warning", "true");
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

/** A user-facing message for a failed response. */
export async function errorFrom(response: Response): Promise<ApiError> {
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
