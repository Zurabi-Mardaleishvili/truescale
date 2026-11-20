import { PasteForm } from "@/components/PasteForm";

const STEPS = [
  ["Paste a link", "From any online store."],
  ["Check the size", "We read the listing and show where every number came from."],
  ["See it in your room", "A life-size box in AR, so you know it fits before you buy."],
] as const;

export default function Home() {
  return (
    <main className="mx-auto w-full max-w-xl flex-1 px-4 pb-16 pt-8 sm:pt-16">
      <h1 className="text-3xl font-bold tracking-tight sm:text-4xl">Will it fit?</h1>
      <p className="mt-3 text-base text-neutral-600 dark:text-neutral-400">
        Paste a product link. TrueScale finds its dimensions and puts a real-size box in your room.
      </p>

      <div className="mt-8">
        <PasteForm />
      </div>

      <ol className="mt-12 space-y-4">
        {STEPS.map(([title, text], i) => (
          <li key={title} className="flex gap-3">
            <span className="flex size-7 shrink-0 items-center justify-center rounded-full bg-blue-50 text-sm font-semibold text-blue-700 dark:bg-blue-950 dark:text-blue-300">
              {i + 1}
            </span>
            <div>
              <p className="font-medium">{title}</p>
              <p className="text-sm text-neutral-600 dark:text-neutral-400">{text}</p>
            </div>
          </li>
        ))}
      </ol>
    </main>
  );
}
