"""parse_structured: JSON-LD, microdata and Open Graph only (fast paths and regex come later).

Drops the page HTML from the state, so it never reaches a checkpoint.
"""

import asyncio
from typing import Any

from langgraph.runtime import Runtime

from app.graph.context import ScanContext
from app.graph.dims import assemble_dims, candidates_from, describe_dims, describe_partial, first_values
from app.graph.state import ScanState
from app.observability.trace import emit, traced
from app.tools.jsonld import ProductData, extract_product
from app.tools.urls import canonical_url

NODE = "parse_structured"
MAX_IMAGES = 8


def found_summary(product: ProductData) -> str:
    if not product.syntaxes:
        return "No structured product data on the page"
    name = f"“{product.name}”" if product.name else "a product"
    count = len(product.dimensions)
    values = "value" if count == 1 else "values"
    return f"Found {name} in {', '.join(product.syntaxes)}: {count} dimension {values}"


@traced(NODE, "Reading the page's structured data")
async def parse_structured(state: ScanState, runtime: Runtime[ScanContext]) -> dict[str, Any]:
    writer = runtime.stream_writer
    page = dict(state.get("page") or {})
    html = page.pop("html", None)
    if not html:
        emit(writer, NODE, "decision", "No page content to read; asking you for the dimensions")
        return {"page": page, "identity": {}, "candidates": [], "dims": None, "missing": ["shape"]}

    # extruct parses the whole page: keep it off the event loop.
    product = await asyncio.to_thread(extract_product, html, page["url"])
    emit(writer, NODE, "tool_result", found_summary(product))

    values, conflicts = first_values(product.dimensions)
    for axis in conflicts:
        emit(writer, NODE, "warning", f"The page gives more than one {axis}; using the first ({values[axis]:g} mm)")
    dims, missing = assemble_dims(values)
    if not missing:
        emit(writer, NODE, "decision", f"Complete dimensions: {describe_dims(dims)}")  # type: ignore[arg-type]
    else:
        emit(writer, NODE, "decision", f"{describe_partial(dims, missing)}; asking you to fill in the rest")

    page.update(name=product.name, images=product.images[:MAX_IMAGES])
    return {
        "page": page,
        "identity": product.identity(),
        # Evidence is public (GET /scans/{id}): cite the page without tracking parameters.
        "candidates": candidates_from(product, canonical_url(page["url"])),
        "dims": dims,
        "missing": missing,
    }
