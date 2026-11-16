import { apiFetch } from "@/lib/api";

export default async function Home() {
  const res = await apiFetch("/health", { cache: "no-store" });
  const data = await res.json();
  return <main className="p-8">Backend says: {JSON.stringify(data)}</main>;
}