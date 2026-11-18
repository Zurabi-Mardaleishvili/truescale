import { Suspense } from "react";
import { apiFetch } from "@/lib/api";

async function Health() {
  const res = await apiFetch("/health", { cache: "no-store" });
  const data = await res.json();
  return <main className="p-8">Backend says: {JSON.stringify(data)}</main>;
}

export default function Home() {
  return (
    <Suspense fallback={<main className="p-8">Loading…</main>}>
      <Health />
    </Suspense>
  );
}