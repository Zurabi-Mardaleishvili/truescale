import Link from "next/link";
import { ErrorIcon, RetryIcon, Spinner, WarningIcon } from "@/components/Icons";

type Props = {
  tone?: "error" | "warning";
  title?: string;
  message: string;
  onRetry?: () => void; // shows a retry button
  retryLabel?: string;
  retrying?: boolean;
  homeLink?: boolean; // shows "Try another link"
};

/** An error or warning box with optional "Retry" and "Try another link" actions. */
export function Notice({ tone = "error", title, message, onRetry, retryLabel = "Retry", retrying, homeLink }: Props) {
  const box =
    tone === "error"
      ? "bg-red-50 text-red-900 ring-red-200 dark:bg-red-950 dark:text-red-200 dark:ring-red-900"
      : "bg-amber-50 text-amber-900 ring-amber-200 dark:bg-amber-950 dark:text-amber-200 dark:ring-amber-900";
  const Icon = tone === "error" ? ErrorIcon : WarningIcon;
  return (
    <div role={tone === "error" ? "alert" : "status"} className={`rounded-2xl p-4 ring-1 ring-inset ${box}`}>
      <div className="flex gap-3">
        <Icon className="mt-0.5 size-5 shrink-0" />
        <div className="min-w-0 flex-1">
          {title && <p className="font-semibold">{title}</p>}
          <p className="text-[15px]">{message}</p>
          {(onRetry || homeLink) && (
            <div className="mt-3 flex flex-wrap items-center gap-3">
              {onRetry && (
                <button
                  type="button"
                  onClick={onRetry}
                  disabled={retrying}
                  className="inline-flex items-center gap-2 rounded-xl bg-white px-4 py-2.5 text-sm font-semibold text-neutral-900 shadow-sm ring-1 ring-inset ring-neutral-300 hover:bg-neutral-50 disabled:opacity-60 dark:bg-neutral-900 dark:text-neutral-100 dark:ring-neutral-700"
                >
                  {retrying ? <Spinner className="size-4" /> : <RetryIcon className="size-4" />}
                  {retryLabel}
                </button>
              )}
              {homeLink && (
                <Link href="/" className="text-sm font-semibold underline underline-offset-2">
                  Try another link
                </Link>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
