import type { Metadata } from "next";
import { Suspense } from "react";
import { ScanFlow } from "@/components/ScanFlow";
import { TraceSkeleton } from "@/components/TracePanel";

export const metadata: Metadata = {
  title: "Measuring… · TrueScale",
};

// The scan id is runtime data (no generateStaticParams), so it's read inside
// Suspense: the heading is the static shell, the rest streams in.
export default function ScanPage({ params }: PageProps<"/scan/[id]">) {
  return (
    <main className="mx-auto w-full max-w-xl flex-1 px-4 pb-16 pt-6">
      <h1 className="mb-4 text-xl font-semibold">Finding the real size</h1>
      <Suspense fallback={<TraceSkeleton />}>
        {params.then(({ id }) => (
          <ScanFlow key={id} id={id} />
        ))}
      </Suspense>
    </main>
  );
}
