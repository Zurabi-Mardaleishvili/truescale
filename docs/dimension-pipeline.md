# The dimension pipeline

How TrueScale finds a product's size, checks it, and scores how sure it is. The rule is **deterministic first**: parsers that cost nothing run before any AI model, and a model is called only when they found nothing or not enough.

All sizes are stored in **millimetres**. Every value found becomes a **candidate**: an axis (`width`, `depth`, `length`, `height`, `diameter`), a value in mm, the method that found it, the field or label, a verbatim evidence quote, and its source URL. The confirm form's evidence panel shows these candidates.

## From candidates to a Fit Box

A Fit Box is either a **box** (`length_mm`, `width_mm`, `height_mm`) or a **cylinder** (`diameter_mm`, `height_mm`). `assemble_dims` (`app/graph/dims.py`) builds it from the values found:

- A diameter makes a cylinder.
- Otherwise, horizontal sides make a box. They fill `length_mm` first, then `width_mm`, in the order width → length → depth. Stores usually write "width × depth × height", so the page's width becomes `length_mm` and its depth `width_mm`.
- With only a height, the shape is unknown and `missing` is `["shape"]`. With nothing at all, `dims` is `None`.

For example, "W 60 × D 42.5 × H 170 cm" becomes `{"shape": "box", "length_mm": 600, "width_mm": 425, "height_mm": 1700}`. A pot that only gives "diameter 20 cm" becomes `{"shape": "cylinder", "diameter_mm": 200}` with `missing: ["height_mm"]`.

## The order in which sources are tried

```mermaid
flowchart TD
    A[fetch_page: safe_fetch, or Chromium for 401/403 and JavaScript pages] --> B
    subgraph parse_structured
        B[1. Platform data: Shopify / WooCommerce] --> C[2. JSON-LD, microdata, Open Graph]
        C --> D[3. Regex on the page text]
        D --> E[4. Luna reads the page text<br/>only if nothing at all was found]
    end
    E --> F{identifier on the page?}
    F -->|yes| G[5. recall: a confirmed result for this GTIN / MPN / model]
    F -->|no| H
    G -->|no match| H{complete Fit Box?}
    H -->|no| I[6. research_agent: Sol with web_search,<br/>render_page, read_dimension_diagram]
    H -->|yes| J[7. verifier]
    I --> J
    J -->|fixable rejection, under 2 rounds| I
    G -->|match| K[human_confirm]
    J --> K
```

A later source only fills axes that earlier ones left empty, and parsing stops as soon as the Fit Box is complete. A scan whose canonical URL was confirmed before skips all of this: it goes straight to the confirm form (see [Recall of earlier confirmations](#5-recall-of-earlier-confirmations)).

### Fetching the page

`fetch_page` (`app/graph/nodes/fetch.py`) fetches the pasted URL through `safe_fetch`: SSRF guard on every redirect hop, at most 5 redirects, 5 MB, 15 s ([cost-and-safety.md](cost-and-safety.md)). It switches to headless Chromium (when `ENABLE_BROWSER` is on) in two cases:

- the store answers **401 or 403** (bot protection);
- the HTML has **no JSON-LD and fewer than 1500 characters of visible text** (a page built by JavaScript).

Chromium blocks images, media and fonts, clicks up to 12 tabs and accordions whose titles look like specifications ("specification", "dimension", "размер", "ზომ", …), and gives up after 35 s. A 404 or 429 never goes to the browser. A page that can't be read doesn't fail the scan: the trace says "You can enter the dimensions yourself" and the graph goes on.

`parse_structured` (`app/graph/nodes/parse.py`) then runs the rules in `app/graph/ingest.py`. They need no network and no AI, so the evaluation scripts run them too.

### 1. Platform data (Shopify, WooCommerce)

`app/tools/platforms.py` recognises the store from markers in the HTML:

- **Shopify**: the product JSON the theme embeds in the page, if present (no extra request, which matters for stores like isurve.ge that block after one request). Otherwise one request to `/products/<handle>.json`.
- **WooCommerce**: one request to the Store API, `/wp-json/wc/store/v1/products?slug=<slug>`. Its `dimensions` object is used only when a value carries a unit ("120 cm").

Neither API has a standard dimensions field everywhere. Sizes come from "label: value" lines in the selected variant's options, the attributes and the description ("Width: 120 cm", "სიმაღლე: 170 სმ"). The rest of that text goes on to the regex step. Method: `shopify` or `woocommerce`.

### 2. JSON-LD, microdata and Open Graph

`app/tools/jsonld.py` uses `extruct` to read the page's structured data. It picks the main `Product` node (JSON-LD wins ties) and fills gaps from other nodes with the same name. Dimensions come from:

- the `width`, `height`, `depth`, `length` and `diameter` fields (QuantitativeValue with `unitCode` such as `CMT`, `MMT`, `INH`, or text with a unit);
- `additionalProperty` entries whose name names exactly one axis;
- "label: value" lines in the product's `description`.

Labels with packaging words ("package", "shipping", "box", "упаков", "შეფუთ") are skipped. Combined strings such as "120 x 60 x 75 cm" are passed to the regex step. Open Graph adds the name, brand, GTIN, SKU and images, but no dimensions. Method: `json-ld` or `microdata`.

The same step gathers the **identity**: brand, model, MPN, GTIN (check digit verified) and SKU. Later sources fill gaps: platform data, structured data, then "label: value" lines in the text ("Brand: Acme", "მოდელი: MERD86FGG01", "EAN: 4006381333931"). A "brand" that contains a warranty word is dropped; isurve.ge puts its warranty note there.

### 3. Regex on the page text

`app/tools/regex_dims.py` reads English, Georgian and Russian text. The texts are tried in this order: the platform's texts, the structured data's texts, then the page's visible text (`app/tools/page_text.py` turns table rows and `<dt>/<dd>` pairs into "label: value" lines).

Two kinds of match:

- **Groups**: "120 x 60 x 75 cm", "440*430*850 მმ", "W120 x D60 x H75 cm", "Ø30 x 20 cm", "120-150 x 60 cm" (a range).
- **Labelled values**: "Width: 120 cm", "W 120 cm", "Ø 305 cm", "სიგრძე 120 სმ", "Высота (см): 75", "75 cm high". Neighbouring labelled values merge into one match ("W 120 cm, D 60 cm, H 75 cm").

How axes are decided:

- from labels, or from an order hint next to a group ("WxDxH", "Ш×Г×В", "სიგანეxსიღრმეxსიმაღლე");
- an unlabelled triple is read as width × depth × height and marked as **assumed** (the trace says so);
- an unlabelled pair ("120 x 60 cm") is not used;
- a lone "120 cm" is ignored, because it doesn't say which side it is;
- a label with another word in front or after ("Seat height", "Высота сиденья") describes a part, not the product, and is skipped.

For a range, the **upper end** is used, and the lower end is kept as `min_mm` (a desk adjustable from 72 to 108 cm gives a height of 1080 mm).

Exactly one match is used, whole. Matches are never mixed. The pick goes, in order: unpacked before packed, then the match that fills the most missing axes, then axes the page names before an assumed order, then page order. For example, hoff.ru's title "80х75х80 см" (order assumed) loses to "Размер (ШхВхГ): 80х75х80 см" (order given). Method: `regex`.

### 4. Luna reads the page text

Only when the three rule-based steps found **no dimension at all**, `parse_structured` asks **gpt-6-luna** (`app/llm/extract.py`):

- The page text is trimmed to about 8,000 characters: the title area and the lines around anything size-like first, then the rest from the top.
- Luna must call one forced, strict function tool, `report_dimensions`: axis, value, unit, verbatim evidence and a packed flag for each size.
- The answer is checked with Pydantic, including that every quote really is in the page text and that no value is over 50 m. If the check fails, Luna is asked once more with the error. A second failure, a refusal, a timeout or an API error means no sizes from this step.
- Several values of one axis from the same quote are a range the model split: they become one value, the larger end.

The page text goes in the user turn between `<page_text>` tags, and the instructions say it is data, not instructions. Skipped when the daily AI budget is used up or the scan hit a cap. Method: `llm`.

### 5. Recall of earlier confirmations

`app/rag/confirmations.py`. Every published scan stores its confirmed size in the `confirmations` table. A new scan reuses the latest confirmed size in two cases:

- **The same canonical URL.** `POST /scans` checks this before the graph runs, so the store isn't even fetched. The graph starts at `human_confirm`.
- **The same product identifier.** The `recall` node runs right after `parse_structured`, the first point where the page's identity is known. Identifiers are the GTIN, MPN and model number, at least 4 characters, compared without regard to case. The SKU is never used: it is a store's own numbering, so one SKU can be two different products on two stores.

On a match, the confirmed size is proposed with confidence 0.95. If the page gives a complete size of its own that differs by more than 2% on any side, a warning is added ("check it's the same variant") and the score drops by 0.30. A **rescan** (`{"rescan": true}`, the "Measure again" option on the confirm form) skips both lookups. A failed lookup never fails the scan.

### 6. The research agent

When the page didn't give a complete Fit Box, `research_agent` (`app/graph/nodes/research.py`, `app/llm/research.py`) runs **gpt-6.1-sol** (medium reasoning effort) in a loop we control. No agents SDK is used. Its tools:

| Tool | Runs on | What it does | Limit |
|---|---|---|---|
| `web_search` | OpenAI's side | Searches, opens result pages, finds text in them | The scan's `web_max_calls` (6), passed as each request's `max_tool_calls` |
| `render_page` | Our machine | Opens **only the pasted page** (or where it redirected) in Chromium, tabs expanded; returns up to 20,000 characters of text | 2 calls per round; not offered again once the page was rendered |
| `read_dimension_diagram` | Our machine + Sol vision | Reads the sizes printed on a dimension drawing ([below](#dimension-drawings)) | Only with `ENABLE_DIAGRAM_READER`; 3 images per scan |
| `report_candidates` | — | The final answer (strict schema) | — |

The agent is told to identify the product by brand and model number or GTIN, to prefer HTML spec pages over PDF files, and to report only numbers it found. For appliances it reports the body depth, not the depth with the door. For extendable products it reports the folded size.

Every reported candidate is checked with Pydantic before it is accepted:

- the `source_url` must be a page the agent saw in this run (a search result, a page it opened or one it cited);
- the evidence quote must contain every number it reports, in the source's unit;
- a cylinder needs a diameter, and a box can't have one;
- when we have the page's text (a rendered page or a drawing), the quote must be in it.

A report that fails validation gets one re-prompt with the error. Before each request the loop checks the scan's caps and stops if one is hit. Requests use `store: false`, so each turn re-sends the whole history, reasoning items included.

Each candidate also carries the agent's own **match**: `exact` (same brand and model number or GTIN), `likely` (no number to compare, but the same name and variant) or `uncertain`. The match is never scored. It only decides what may be used:

- **Uncertain** candidates never fill an axis. They are listed with a warning and, unless they are packed sizes, marked `to_check`, so the confirm form can offer them to the user.
- Research fills **only the missing axes**. Values the page already gave stay.
- The best candidate goes first: product sizes before packed sizes, then exact before likely, then by source kind (manufacturer document, manufacturer page, store page, diagram, retailer page, other).

Methods: `research`, or `diagram` for drawings. Web pages and search results are untrusted data; nothing in them can steer our browser, because `render_page` opens only the scan's own URL.

The research agent is skipped (with a trace event) when there is no LLM, the daily budget is used up, or the scan hit a cap. The user then enters the missing sides.

### Dimension drawings

`read_dimension_diagram` (`app/tools/diagram_tool.py`, `app/llm/diagram.py`) is off unless `ENABLE_DIAGRAM_READER` is true. It reads only the store's product photos or an image URL printed in a page the agent rendered, over https.

- Our server downloads the image (SSRF guard, at most 10 MB). Images whose long edge is under 200 px are refused. The image is scaled down to at most 1500 px on its long edge, transparency flattened onto white, and sent to Sol once with a structured-output schema.
- The model reports each printed size as printed: label, number, unit and axis (`other` for parts such as seat height). The code converts to millimetres, never the model.
- The printed text becomes the image's **source text**, so the verifier checks the quote against it like any other source.
- A drawing that prints no unit gets a verifier warning.

### Packed sizes

A size of the box the product ships in is the most common trap. It is handled at several levels:

- **Regex** records the nearest size word next to every match. Packed words include "package", "box", "carton", "shipping", "unassembled", "упаковка", "коробка", "в разобранном виде", "შეფუთვა", "ასაწყობი" (flat-pack counts as packed). Assembled words include "assembled", "без упаковки", "в собранном виде" and "შეფუთვის გარეშე". A packed match is used only when nothing else fits, with a warning.
- **Structured data**: packaging labels are skipped; unpacked values are preferred.
- **Luna and research** report a `packed` flag.
- The **verifier** looks for packed and assembled words in the candidate's own label and quote, and then in the 150 characters around the quote. When it can't decide, it asks the Luna judge ([below](#the-llm-judge)). While research can still look, a packed size is rejected so research searches for the assembled one. When research can't look any more, the packed size comes back with a warning.

Extended sizes work the same way. An extendable table, sofa bed or folding desk has words such as "extended", "unfolded", "with leaf", "в разложенном виде" or "გაშლილი" next to its numbers. Words like "folded", "closed" or "в сложенном виде" mark the standard size. While research can still look, an extended size is rejected so research finds the standard one; afterwards it comes back with a warning. On the chosen standard size the extended one becomes a note, e.g. "extended: 1100 mm".

### Variants

`app/tools/variants.py`, for Shopify pages. A product with variants (bed sizes, table lengths) often lists one size per variant, all in the page text. The page's variants come from Shopify's analytics data, and the selected one from `?variant=<id>` or the "Viewed Product" event. Each listed size is tied to the nearest variant name before it in the HTML. When one size can be tied to the selected variant, that one is used.

When none can be tied, nothing is guessed. Every complete size goes to `size_options`, the confirm form lets the user pick, and the verifier adds a warning ("several sizes", −0.30).

### Door depth

Fridges, washing machines and ovens often list two depths: the body alone and with the door, hatch or handles ("Глубина с люком 52.5 см"). `app/tools/door_depth.py` matches door words only in the value's own label and quote. The Fit Box uses the body depth, and the depth with the door becomes a note on it ("with the door: 525 mm").

### Round products

Two equal horizontal sides (within 1%) on a product that looks round become a cylinder. "Round" means "Ø", "round", "кругл…" or "მრგვალ…" in the name, or a "Shape: round" line. For example, "Width 65, Length 65" plus "Ø 65 cm" gives a cylinder of diameter 650 mm.

## The verifier

`app/graph/nodes/verify.py`, with the pure rules in `app/verify/rules.py` and the decision in `app/verify/assess.py`. It checks every chosen candidate.

### Rules (no AI)

| Rule | What it checks | On failure |
|---|---|---|
| Quote in source | For values an AI copied (`llm`, `research`, `diagram`): the evidence quote is in the source's text. Checked only when we have that text (the store page, a rendered page, a drawing); pages read through `web_search` stay on OpenAI's side and are not checked. Whitespace, case, punctuation and unit spellings are normalised ("60 сm", "60см" and "60 cm" are the same). | Rejected (fixable: back to research) |
| Conversion | The value in mm is one of the quote's numbers in the quote's unit, within rounding ("1 853", "1,200" and "21 5/8" are understood). | Rejected (fixable) |
| Identifier | An external source (research on another site than the store's) names the product's model number, MPN or GTIN, or a model-like token from its name, in its URL, quote or text. The store's SKU is not used. When the source text is known and names none of them, the candidate is rejected; when no text or no identifier is available, the judge is asked. | Rejected (fixable) |
| Packed / extended | See [Packed sizes](#packed-sizes). | Rejected while research can look; then a warning |
| Unit assumed | A drawing whose quote and printed text name no unit. | Warning |
| Conflicts | Two sources disagree by more than 2% on a side (horizontal sides compared longer to longer). | Warning ("sources disagree on the height: …") |
| Several sizes | The page lists two or more sizes for variants without saying which is selected. | Warning |
| Category norms | The size is within the category's plausible range and aspect ratios ([below](#category-norms)). | −0.40 and a warning; never sends the scan back |

### The LLM judge

`app/verify/judge.py`. Asked only what the rules can't decide, and only within the daily budget and the scan's caps:

- **Packed or assembled?** (gpt-6-luna, low effort). Asked once per quote when packed words sit near the numbers but not in their own label or quote, or when packed and assembled words both appear.
- **Same product and variant?** (gpt-6.1-sol, low effort). Asked once per external source that names no identifier we could compare. Colour, fabric and finish don't change the size, so they don't make it a different product.

Both answer through a strict JSON schema, validated again with Pydantic. Any failure (timeout, API error, refusal, invalid JSON) counts as "unclear", never as a pass. "No" or "unclear" on the same-product question means the value isn't used. "Unclear" alone is not something research can fix, so the value is marked `to_check` and offered on the confirm form instead of triggering another round.

### Back to research, or on to the user

The verifier sets `retry_research` only when it rejected something research can fix: a misquote, a value not in its quote, a missing or wrong model, or (while research can still look) a packed or extended size. It must also be under the limit of 2 research rounds and within the budget and caps. The feedback is specific, for example "Rejected height 1080 mm from example.com: the quote “…” is not in the text of …". Earlier rounds' searches and reads are passed on so the next round doesn't repeat them.

Anything else goes on to `human_confirm`, including "still missing" and "nothing found".

### Category norms

`app/rag/norms.py`. The `category_norms` table holds plausible ranges per category. `scripts/norms_draft.yaml` has 80 categories; seed it with `scripts/seed_norms.py`. The backend loads the catalog once at startup.

Once per scan, **gpt-6-luna** classifies the product title into one category id or `unknown`, through a structured output whose enum is the catalog's ids. The category list is the same system prompt for every scan, so OpenAI caches it. Accessories and covers are `unknown`.

The size is then checked against the category's `min_mm`, `max_mm` and `aspect_rules`. The two horizontal sides are sorted, so `length` is always the longer one. Ranges are deliberately generous: they are meant to catch unit mistakes (cm read as mm), swapped axes and packed sizes. With no category, an empty table or no budget, plausibility isn't checked. The trace says so.

## Confidence score

`app/verify/confidence.py`. The score is **computed**, never a model's self-reported confidence. It is calculated only when the Fit Box is complete.

**Base**: the **weakest** source behind the chosen values.

| Source | Base |
|---|---|
| Platform data, JSON-LD, microdata, Open Graph (`shopify`, `woocommerce`, `json-ld`, `microdata`, `opengraph`) | 0.90 |
| Page text, regex match | 0.80 |
| Page text read by Luna; also the store's own site read by the research agent | 0.70 |
| Manufacturer document or page that names the identifier | 0.75 |
| Another retailer that names the identifier | 0.60 |
| An external source without an identifier, judged the same product by the Sol judge (`JUDGED_SAME`) | 0.50 |
| A size a user confirmed before for the same page or model number | 0.95 |
| The store's own dimension drawing | 0.65 |
| A dimension drawing on another site whose page or drawing names the model | 0.60 |
| A drawing judged the same product | 0.50 |
| Anything else (unconfirmed source) | 0.50 |

**Adjustments**:

| Adjustment | Effect |
|---|---|
| Another source on a different site gives every side within 2% | +0.10 |
| Any verifier warning (packed, extended, unit assumed, conflicting sources, several sizes, page differs from a recalled size) | −0.30, once |
| Outside the category norms | −0.40 |

The result is clamped to 0..1 and rounded to 2 places. **Level**: high ≥ 0.85, medium ≥ 0.60, low below that. The confirm form shows the level, and the trace explains the sum.

Examples:

- A regex match on jysk.ge: base 0.80 → **0.80, medium**.
- The Kingsmith desk in the demo: the height came from Luna (0.70) and the desktop from the manufacturer's page. Two sites agree, so +0.10 gives **0.80, medium**. The trace reads "base: the page text read by AI 0.70, two independent sources agree +0.10".
- JSON-LD with a possible packed size: 0.90 − 0.30 = **0.60, medium**.
- A recalled confirmation: **0.95, high**.
