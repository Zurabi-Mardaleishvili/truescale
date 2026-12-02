# Evaluation

The evaluation set measures how often the pipeline finds the right size, by which path, and at what cost. It runs the real graph on saved store pages and compares the result with sizes checked by hand.

## The files

| Path | What |
|---|---|
| `eval/urls.txt` | One `<fixture name> <url>` per line (23 URLs); `#` starts a comment. |
| `eval/fixtures/<name>.html.gz` | The saved page: raw HTML, scripts included, UTF-8, gzipped. |
| `eval/fixtures/<name>.json` | Fetch details (`url`, `final_url`, `source`, `fetched_at`, `canonical_url`) and `found`: a snapshot of what the deterministic parsers read from the page. |
| `eval/fixtures/<name>.api.json` | Optional: the Shopify or WooCommerce product API's answer, saved when the page doesn't embed the product data itself. |
| `eval/fixtures/expected.yaml` | The hand-verified sizes, one entry per fixture. |
| `eval/run_eval.py` | The runner. |
| `eval/results/<date>.md` and `.json` | Reports. |

### expected.yaml

```yaml
jysk_gribskov_table:
  url: "https://jysk.ge/product/dining-table-gribskov-%C3%B8120-oak-3640295/"
  shape: cylinder
  dims_mm: {diameter: 1200, height: 750}
  verified: true
  notes: "Where the numbers are on the page, traps (packed sizes, variants), what the pipeline needs."
```

- `dims_mm` is the **assembled** product in millimetres. A box has a height and two horizontal sides, named as the page names them (`width`, `depth` or `length`); a cylinder has `diameter` and `height`. A side the store doesn't give is left out, and `notes` says so.
- `verified: true` only after the numbers were checked against the live page by hand. Unverified entries are left out of the accuracy totals.
- `save_fixture.py` adds a blank entry for a new fixture and never edits existing ones. After that, the file is edited only by hand.

## Saving a fixture

From `agent-service/`:

```powershell
uv run python ..\scripts\save_fixture.py <name> <url>
```

This fetches the page once through `safe_fetch`, plus the product API when needed (one extra request). It writes `<name>.html.gz`, `<name>.api.json` if any, and `<name>.json`, and adds a blank entry to `expected.yaml`. Then:

1. Check the size on the live page by hand.
2. Fill in `expected.yaml` and set `verified: true`.
3. Add the line to `eval/urls.txt`.

`--offline` fetches nothing. It reads `eval/fixtures/<name>.html` if present (a page saved from the browser), compresses it to `<name>.html.gz` and deletes the `.html`. Otherwise it re-reads the existing `.html.gz`. Use it to refresh the `found` snapshot after a deliberate parser change:

```powershell
uv run python ..\scripts\save_fixture.py jysk_gribskov_table https://jysk.ge/product/dining-table-gribskov-%C3%B8120-oak-3640295/ --offline
```

### isurve.ge

isurve.ge (Shopify) sits behind Cloudflare. It answers HTTP 429 after a single plain request, and waiting out `Retry-After` doesn't clear the block.

- **Never** fetch it in a loop or a batch: one request per page at most.
- Don't rely on live fetches from it for the demo: use cached results and replay mode ([demo.md](demo.md)).
- To save a new isurve.ge fixture, open `view-source:<url>` in Chrome, press Ctrl+S, and save it as `eval/fixtures/<name>.html`. Then run:

  ```powershell
  uv run python ..\scripts\save_fixture.py <name> <url> --offline
  ```

- Its JSON-LD has no dimension fields, and its `brand` is a warranty note. Dimensions, brand and model are "label: value" lines in the description (e.g. "სიმაღლე: 170 სმ", "მწარმოებელი: MIDEA მოდელი: MERD86FGG01").
- Don't use isurve.ge fixtures with `scripts/model3d_live.py`, which downloads the product photos from the store.

## Running the evaluation

From `agent-service/`:

```powershell
uv run --env-file .env python ..\eval\run_eval.py
uv run --env-file .env python ..\eval\run_eval.py --max-usd 0.50 --only alta_samsung_fridge ikea_lack_side_table
uv run --env-file .env python ..\eval\run_eval.py --force-research --max-usd 1.50
```

| Option | Meaning |
|---|---|
| `--max-usd` | No new scan starts once the run's estimated cost passes this (default 1.00). |
| `--only <names>` | Run only these fixtures (default: every line of `eval/urls.txt`). |
| `--force-research` | Measure the research agent: see below. |

What a run does:

- Every URL runs through the **real graph**: `fetch_page → parse_structured → research_agent ⇄ verifier`, with real Luna and Sol calls and the normal per-scan caps. **It costs money.**
- It uses an in-memory checkpointer and stops at the `human_confirm` pause. Nothing is published or written to the database, so these scans don't count in `daily_usage`.
- A URL with a saved fixture is served only from `eval/fixtures/`: there is no live request to the store, its product API included. `render_page` returns the fixture's text.
- A URL without a fixture is fetched live through `safe_fetch`, with the browser off.
- Two scans run at a time. Runs are never traced to LangSmith, so the times are the pipeline's own.

**`--force-research`** runs every fixture with a verified size through the full graph with the page's sizes ignored. `parse_structured` keeps the name, identity and page text, then drops every size, so the research agent and the verifier have to find it. `render_page` is off, because the saved page holds the answer.

## The report

`eval/results/<date>.md`, with the same data in `.json`. A second run on the same day writes `<date>-2`, then `-3`, and so on; `--force-research` runs add `-research`.

Per URL:

- the expected and found sizes;
- the error per side in mm and %;
- whether it is within 2%;
- the path taken (platform data, JSON-LD, regex, Luna, research agent, judge);
- research rounds, confidence, cost and time.

Totals:

- the share of verified sizes within 2% and within 5%;
- the share not found and the share wrong;
- the share of scans with no AI call;
- the average and total cost.

Horizontal sides are compared longer to longer and shorter to shorter, so a page that swaps width and depth still counts as right. "Within N%" means a complete Fit Box with the right shape and no verified side off by more than N%.

The reports now in `eval/results/` are from 2026-11-22, before the app moved to OpenAI models. Run the evaluation again for current numbers.

## The fixture snapshot test

`agent-service/tests/test_fixtures.py` needs no network and no AI. It checks that:

- every fixture has its files and an `expected.yaml` entry;
- every verified entry is well formed (a shape, and positive sides that fit it);
- the deterministic parsers still find exactly what each `found` snapshot says.

It also reports entries not yet verified as a skipped test with their names. After a deliberate parser change, refresh the snapshot with `save_fixture.py <name> <url> --offline`.
