"use client";

import { useSyncExternalStore } from "react";
import { getAccessCode, setAccessCode, subscribeAccessCode } from "@/lib/api";

/** The stored access code (null on the server and until one is saved). */
export function useAccessCode(): string | null {
  return useSyncExternalStore(subscribeAccessCode, getAccessCode, () => null);
}

type Props = {
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
};

/** The code input, shown only while no code is stored; otherwise a "change" link. */
export function AccessCodeField({ value, onChange, disabled }: Props) {
  const stored = useAccessCode();
  if (stored) {
    return (
      <p className="text-sm text-neutral-500 dark:text-neutral-400">
        Access code saved for this tab.{" "}
        <button
          type="button"
          onClick={() => setAccessCode(null)}
          className="font-medium text-blue-600 underline-offset-2 hover:underline dark:text-blue-400"
        >
          Change
        </button>
      </p>
    );
  }
  return (
    <label className="block">
      <span className="text-sm font-medium">Access code</span>
      <input
        type="password"
        autoComplete="off"
        required
        value={value}
        disabled={disabled}
        onChange={(e) => onChange(e.target.value)}
        placeholder="Given to you at the demo"
        className="mt-1 block w-full rounded-xl border border-neutral-300 bg-white px-4 py-3 text-base outline-none focus:border-blue-500 focus:ring-2 focus:ring-blue-500/30 dark:border-neutral-700 dark:bg-neutral-900"
      />
    </label>
  );
}

/** Save a typed code before a request (no-op when the field was hidden). */
export function saveTypedCode(typed: string): void {
  const code = typed.trim();
  if (code) setAccessCode(code);
}
