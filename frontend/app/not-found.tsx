import Link from "next/link";

export default function NotFound() {
  return (
    <main className="mx-auto w-full max-w-xl flex-1 px-4 pb-16 pt-10">
      <h1 className="text-2xl font-semibold">Page not found</h1>
      <p className="mt-2 text-[15px] text-neutral-600 dark:text-neutral-400">
        This link doesn&apos;t lead anywhere. Paste a product link to measure it.
      </p>
      <Link href="/" className="mt-5 inline-block rounded-xl bg-blue-600 px-4 py-3 text-[15px] font-semibold text-white">
        Paste a product link
      </Link>
    </main>
  );
}
