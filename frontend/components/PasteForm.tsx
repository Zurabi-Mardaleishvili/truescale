"use client";

import { useRouter } from "next/navigation";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { AccessCodeField, saveTypedCode } from "@/components/AccessCodeField";
import { Notice } from "@/components/Notice";
import { networkErrorMessage } from "@/lib/api";
import { applyReplayParam } from "@/lib/demo";
import { startScan } from "@/lib/live-scan";

/** "isurve.ge/products/x" → "https://isurve.ge/products/x" (the backend wants a scheme). */
export function withScheme(raw: string): string {
  const url = raw.trim();
  return /^https?:\/\//i.test(url) ? url : `https://${url}`;
}

export function PasteForm() {
  const router = useRouter();
  const [url, setUrl] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(applyReplayParam, []); // the hidden ?replay=1 (plan section 10)

  // With cacheComponents, Next.js hides this page with <Activity> instead of unmounting it,
  // so after a successful start `busy` would still be true when the user comes back.
  // Reset the form when the page is hidden, so the next visit starts fresh.
  const startedRef = useRef(false);
  useLayoutEffect(() => {
    return () => {
      if (startedRef.current) {
        startedRef.current = false;
        setBusy(false);
        setError(null);
        setUrl("");
      }
    };
  }, []);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    await start();
  }

  async function start() {
    setError(null);
    setBusy(true);
    saveTypedCode(code);
    try {
      const id = await startScan(withScheme(url));
      startedRef.current = true;
      router.push(`/scan/${encodeURIComponent(id)}`);
    } catch (err) {
      setError(networkErrorMessage(err));
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="space-y-4">
      <label className="block">
        <span className="text-sm font-medium">Product link</span>
        <input
          type="text"
          inputMode="url"
          autoCapitalize="none"
          autoCorrect="off"
          spellCheck={false}
          autoComplete="off"
          required
          value={url}
          disabled={busy}
          onChange={(e) => setUrl(e.target.value)}
          onBlur={() => url.trim() && setUrl(withScheme(url))}
          placeholder="https://store.example/products/…"
          className="mt-1 block w-full rounded-xl border border-neutral-300 bg-white px-4 py-3 text-base outline-none focus:border-blue-500 focus:ring-2 focus:ring-blue-500/30 dark:border-neutral-700 dark:bg-neutral-900"
        />
      </label>

      <AccessCodeField value={code} onChange={setCode} disabled={busy} />

      {error && <Notice message={error} onRetry={url.trim() ? start : undefined} retryLabel="Try again" retrying={busy} />}

      <button
        type="submit"
        disabled={busy}
        className="w-full rounded-xl bg-blue-600 px-4 py-3.5 text-base font-semibold text-white hover:bg-blue-700 disabled:opacity-60"
      >
        {busy ? "Starting…" : "Show me the real size"}
      </button>
    </form>
  );
}
