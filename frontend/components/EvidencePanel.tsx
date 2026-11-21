import { ExternalIcon, WarningIcon } from "@/components/Icons";
import type { Evidence } from "@/lib/types";
import { mmToCmText } from "@/lib/units";

const METHOD_LABELS: Record<string, string> = {
  "json-ld": "the store's product data (JSON-LD)",
  microdata: "the store's product data (microdata)",
  opengraph: "the page's Open Graph tags",
  shopify: "the store's Shopify product data",
  woocommerce: "the store's WooCommerce product data",
  regex: "the product description",
  llm: "the product description, read by AI",
  confirmation: "a size confirmed in an earlier scan",
};

const RESEARCH_LABELS: Record<NonNullable<Evidence["source_kind"]>, string> = {
  manufacturer_document: "the manufacturer's document",
  manufacturer_page: "the manufacturer's website",
  retailer_page: "another retailer's page",
  store_page: "the store's page, opened in a browser",
  other: "a web page",
};

const AXIS_LABELS: Record<string, string> = {
  width: "Width",
  depth: "Depth",
  height: "Height",
  length: "Length",
  diameter: "Diameter",
};

function isPdf(url: string): boolean {
  try {
    return new URL(url).pathname.toLowerCase().endsWith(".pdf");
  } catch {
    return false;
  }
}

/** "the manufacturer's PDF", "the store's product data (JSON-LD)", … (after "Found in"). */
export function sourceLabel(item: Evidence): string {
  if (item.method !== "research") return METHOD_LABELS[item.method] ?? item.method;
  if (item.source_kind === "manufacturer_document" && isPdf(item.source_url)) return "the manufacturer's PDF";
  if (item.source_kind) return RESEARCH_LABELS[item.source_kind];
  return `a web search result (${item.field})`;
}

function capitalize(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function host(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}

/** Values without a "chosen" flag come from older scans: then they all count as used. */
function isUsed(item: Evidence, evidence: Evidence[]): boolean {
  return evidence.some((e) => e.chosen != null) ? item.chosen === true : !item.rejected;
}

function Flag({ tone, children }: { tone: "amber" | "red"; children: React.ReactNode }) {
  const cls =
    tone === "red"
      ? "bg-red-50 text-red-800 dark:bg-red-950 dark:text-red-300"
      : "bg-amber-50 text-amber-900 dark:bg-amber-950 dark:text-amber-200";
  return (
    <p className={`mt-1 flex items-start gap-1.5 rounded-lg px-2 py-1 text-xs ${cls}`}>
      <WarningIcon className="mt-px size-3.5 shrink-0" />
      <span>{children}</span>
    </p>
  );
}

function Item({ item }: { item: Evidence }) {
  return (
    <li className="py-3 first:pt-0 last:pb-0">
      <p className="flex flex-wrap items-baseline gap-x-2">
        <span className="font-medium">{AXIS_LABELS[item.axis] ?? item.axis}</span>
        <span className="text-lg font-semibold tabular-nums">
          {item.min_mm != null ? `${mmToCmText(item.min_mm)}–` : ""}
          {mmToCmText(item.value_mm)} cm
        </span>
      </p>
      {item.rejected && <Flag tone="red">Not used: {item.rejected}</Flag>}
      {!item.rejected && item.warning && <Flag tone="amber">{capitalize(item.warning)}</Flag>}
      {!item.rejected && !item.warning && item.packed && <Flag tone="amber">May be the packed (box) size</Flag>}
      {item.match === "uncertain" && <Flag tone="amber">Possible match only, not used: check it&apos;s the same product</Flag>}
      {item.note && <p className="mt-1 text-xs text-neutral-500 dark:text-neutral-400">{item.note}</p>}
      <blockquote className="mt-1.5 border-l-2 border-neutral-300 pl-3 text-sm text-neutral-700 dark:border-neutral-700 dark:text-neutral-300">
        “{item.evidence}”
      </blockquote>
      <p className="mt-1.5 text-xs text-neutral-500 dark:text-neutral-400">
        Found in {sourceLabel(item)} ·{" "}
        <a
          href={item.source_url}
          target="_blank"
          rel="noopener noreferrer"
          className="font-medium text-blue-700 underline underline-offset-2 dark:text-blue-300"
        >
          {host(item.source_url)}
          <ExternalIcon className="ml-0.5 inline size-3" />
        </a>
      </p>
    </li>
  );
}

/** Where every number came from: the values used first, the rest folded away. */
export function EvidencePanel({ evidence, emptyText }: { evidence: Evidence[]; emptyText?: string }) {
  if (evidence.length === 0) {
    return (
      <p className="text-sm text-neutral-500 dark:text-neutral-400">
        {emptyText ?? "We didn't find any dimensions to show here."}
      </p>
    );
  }
  const used = evidence.filter((item) => isUsed(item, evidence));
  const others = evidence.filter((item) => !isUsed(item, evidence));
  return (
    <div>
      {used.length > 0 ? (
        <ul className="divide-y divide-neutral-100 dark:divide-neutral-800">
          {used.map((item, i) => (
            <Item key={`used-${item.axis}-${i}`} item={item} />
          ))}
        </ul>
      ) : (
        <p className="text-sm text-neutral-500 dark:text-neutral-400">None of the values found were used.</p>
      )}
      {others.length > 0 && (
        <details className="mt-3 text-sm">
          <summary className="cursor-pointer font-medium text-neutral-700 dark:text-neutral-300">
            {others.length} other value{others.length === 1 ? "" : "s"} found, not used
          </summary>
          <ul className="mt-3 divide-y divide-neutral-100 dark:divide-neutral-800">
            {others.map((item, i) => (
              <Item key={`other-${item.axis}-${i}`} item={item} />
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

/** Values used for the size that may be the packed size: the confirm form warns about them. */
export function packedWarnings(evidence: Evidence[]): Evidence[] {
  return evidence.filter(
    (item) => isUsed(item, evidence) && !item.rejected && (item.packed || /packed|package/i.test(item.warning ?? "")),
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
          className="h-36 w-36 shrink-0 snap-start rounded-xl border border-neutral-200 bg-white object-contain dark:border-neutral-800"
        />
      ))}
    </div>
  );
}
