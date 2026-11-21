"use client"; // Error boundaries must be Client Components

import { useEffect } from "react";
import { Notice } from "@/components/Notice";

/** Any page that crashes while rendering: a message, Retry (re-renders the segment) and a way home. */
export default function Error({ error, retry }: { error: unknown; retry: () => void }) {
  useEffect(() => {
    console.error(error);
  }, [error]);

  return (
    <main className="mx-auto w-full max-w-xl flex-1 px-4 pb-16 pt-6">
      <Notice
        title="Something went wrong on this page"
        message="It may be a hiccup in the connection. Try again, or start over with another link."
        onRetry={() => retry()}
        retryLabel="Try again"
        homeLink
      />
    </main>
  );
}
