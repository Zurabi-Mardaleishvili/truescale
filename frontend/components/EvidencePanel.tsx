import type { Evidence } from "@/lib/types";
import { mmToCmText } from "@/lib/units";

const METHOD_LABELS: Record<string, string> = {
  "json-ld": "the store's structured data (JSON-LD)",
  microdata: "the store's structured data (microdata)",
  opengraph: "the page's Open Graph tags",
  shopify: "the store's Shopify product data",
  woocommerce: "the store's WooCommerce product data",
  regex: "the page text",
  llm: "the page text (read by AI)",
  confirmation: "a size confirmed in an earlier scan",
};

/** Research candidates name their kind of source in `field` ("manufacturer document", "another retailer"). */
function sourceLabel(item: Evidence): string {
  if (item.method === "research") return `a web search result (${item.field})`;
  return METHOD_LABELS[item.method] ?? item.method;
}

function host(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}

function capitalize(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** Where every number came from. */
export function EvidencePanel({ evidence }: { evidence: Evidence[] }) {
  if (evidence.length === 0) {
    return (
      <p className="text-sm text-neutral-500 dark:text-neutral-400">
        The page didn&apos;t list any dimensions we could read.
      </p>
    );
  }
  return (
    <ul className="space-y-3">
      {evidence.map((item, i) => (
        <li key={`${item.axis}-${i}`} className="text-sm">
          <p>
            <span className="font-medium">{capitalize(item.axis)}</span>{" "}
            <span className="tabular-nums">
              {item.min_mm != null ? `${mmToCmText(item.min_mm)}–` : ""}
              {mmToCmText(item.value_mm)} cm
            </span>
            {item.packed && !item.warning && !item.rejected && (
              <span className="ml-2 text-xs text-amber-700 dark:text-amber-400">may be the packed size</span>
            )}
            {item.rejected && (
              <span className="ml-2 text-xs text-red-700 dark:text-red-400">not used: {item.rejected}</span>
            )}
            {!item.rejected && item.warning && (
              <span className="ml-2 text-xs text-amber-700 dark:text-amber-400">{item.warning}</span>
            )}
            {item.match === "uncertain" && (
              <span className="ml-2 text-xs text-amber-700 dark:text-amber-400">
                possible match only, not used: check it&apos;s the same product
              </span>
            )}
          </p>
          {item.note && <p className="mt-0.5 text-xs text-neutral-500 dark:text-neutral-400">{item.note}</p>}
          <blockquote className="mt-1 border-l-2 border-neutral-300 pl-3 text-neutral-700 dark:border-neutral-700 dark:text-neutral-300">
            “{item.evidence}”
          </blockquote>
          <p className="mt-1 text-xs text-neutral-500 dark:text-neutral-400">
            Found in {sourceLabel(item)} on{" "}
            <a href={item.source_url} target="_blank" rel="noopener noreferrer" className="underline underline-offset-2">
              {host(item.source_url)}
            </a>
          </p>
        </li>
      ))}
    </ul>
  );
}

/** Store image URLs often repeat at several sizes: keep one of each. */
function uniqueImages(images: string[], limit: number): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const url of images) {
    const key = url.replace(/^https?:/, "").replace(/\?.*$/, "").replace(/_\d+x\d*(?=\.\w+$)/, "");
    if (!seen.has(key)) {
      seen.add(key);
      out.push(url);
    }
    if (out.length === limit) break;
  }
  return out;
}

export function ProductPhotos({ images, name }: { images: string[]; name: string | null }) {
  const shown = uniqueImages(images, 4);
  if (shown.length === 0) return null;
  return (
    <div className="-mx-4 flex snap-x gap-3 overflow-x-auto px-4 pb-1">
      {shown.map((src) => (
        // Store images come from any domain, so next/image's remotePatterns can't list them.
        // eslint-disable-next-line @next/next/no-img-element
        <img
          key={src}
          src={src}
          alt={name ?? "Product photo"}
          loading="lazy"
          referrerPolicy="no-referrer"
          className="h-32 w-32 shrink-0 snap-start rounded-xl border border-neutral-200 bg-white object-contain dark:border-neutral-800"
        />
      ))}
    </div>
  );
}
