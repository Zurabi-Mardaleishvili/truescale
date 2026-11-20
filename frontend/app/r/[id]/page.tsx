import type { Metadata } from "next";
import { Suspense } from "react";
import { ResultSkeleton, ResultView } from "@/components/ResultView";

export const metadata: Metadata = {
  title: "Your Fit Box · TrueScale",
  description: "See this product at its real size in your room.",
};

// The scan is fetched in the browser, not on the server: GET /scans/{id} is
// rate-limited per network, and server-side fetches would all share Vercel's.
export default function ResultPage({ params }: PageProps<"/r/[id]">) {
  return (
    <main className="mx-auto w-full max-w-4xl flex-1 px-4 pb-16 pt-6">
      <Suspense fallback={<ResultSkeleton />}>
        {params.then(({ id }) => (
          <ResultView id={id} />
        ))}
      </Suspense>
    </main>
  );
}
