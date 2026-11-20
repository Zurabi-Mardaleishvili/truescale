// POST to the backend and read its NDJSON stream line by line.
// EventSource can't POST or send headers, so this uses fetch and a reader.

import { apiFetch, errorFrom } from "@/lib/api";
import type { StreamEvent } from "@/lib/types";

/** Parse NDJSON from a byte stream, yielding each complete line's JSON as it arrives. */
export async function* readNdjson<T>(body: ReadableStream<Uint8Array>): AsyncGenerator<T> {
  const reader = body.getReader();
  const decoder = new TextDecoder(); // UTF-8; stream mode keeps multi-byte characters split across chunks intact
  let buffer = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let newline: number;
      while ((newline = buffer.indexOf("\n")) >= 0) {
        const line = buffer.slice(0, newline).trim();
        buffer = buffer.slice(newline + 1);
        if (line) yield JSON.parse(line) as T;
      }
    }
    const rest = (buffer + decoder.decode()).trim(); // a last line without "\n"
    if (rest) yield JSON.parse(rest) as T;
  } finally {
    reader.releaseLock();
  }
}

/** POST `body` as JSON to `path` and yield the streamed events. Throws ApiError on HTTP errors. */
export async function* postStream(
  path: string,
  body: unknown,
  signal?: AbortSignal,
): AsyncGenerator<StreamEvent> {
  const response = await apiFetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  if (!response.ok) throw await errorFrom(response);
  if (!response.body) throw new Error("The server sent no stream.");
  yield* readNdjson<StreamEvent>(response.body);
}
