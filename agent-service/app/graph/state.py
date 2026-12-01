"""Graph state (plan section 3.6). All dimensions are millimetres."""

from typing import Any, Literal, NotRequired, TypedDict

from app.budget.scan import ScanUsage

Shape = Literal["box", "cylinder"]


class Dims(TypedDict, total=False):
    """A Fit Box: box (length, width, height) or cylinder (diameter, height).

    Found dims may be partial (ScanState.missing lists the gaps); confirmed dims are complete.
    """

    shape: Shape
    length_mm: float
    width_mm: float
    height_mm: float
    diameter_mm: float


class Candidate(TypedDict):
    """One dimension value and where it came from (the evidence panel)."""

    axis: str  # width | height | depth | length | diameter
    value_mm: float  # for a range, the upper end
    method: str  # shopify | woocommerce | json-ld | microdata | regex | llm | research | diagram
    field: str  # e.g. "description: სიმაღლე", "page text"; for research the kind of source ("manufacturer document")
    evidence: str  # the value as it appears in the source
    source_url: str  # for a diagram: the image
    page_url: NotRequired[str]  # diagram: the page the image is on (the store page for its own photos)
    chosen: NotRequired[bool]  # this value is in the found dims
    packed: NotRequired[bool]  # packed-size words sit next to it (plan 3.4)
    min_mm: NotRequired[float]  # the lower end of a range ("120-150 cm")
    unit: NotRequired[str]  # research: the unit the source wrote the numbers in
    note: NotRequired[str]  # e.g. "with the door: 525 mm" next to an appliance's body depth
    match: NotRequired[str]  # research: exact | likely | uncertain (the agent's own view; never scored)
    source_kind: NotRequired[str]  # research: manufacturer_document | manufacturer_page | retailer_page | store_page | other
    rejected: NotRequired[str]  # the verifier dropped it from the dims, and why
    warning: NotRequired[str]  # the verifier's warning about it (possible packed size, ...)
    # Not used, but may be right: an uncertain research match, or a source the judge couldn't
    # confirm is this exact product. The confirm form offers it to the user to check and use.
    to_check: NotRequired[bool]


class ResearchLog(TypedDict):
    """What the research agent did in earlier rounds, so a later round doesn't repeat it."""

    searches: list[str]  # web_search queries
    reads: list[str]  # URLs opened through web search
    rendered: bool  # render_page opened the store's page
    diagrams: NotRequired[list[str]]  # images read with read_dimension_diagram (missing in older scans)


class ScanState(TypedDict, total=False):
    scan_id: str
    url: str
    canonical_url: str
    # final url, HTTP status, name, images, primary_image; "html" only between fetch_page and
    # parse_structured, which drops it so it never reaches a checkpoint.
    page: dict[str, Any]
    identity: dict[str, str]  # brand, model, mpn, gtin, sku
    candidates: list[Candidate]
    dims: Dims | None
    # A product whose page lists one size per variant without tying one to the selected variant:
    # every size, for the confirm form ({label, dims, evidence}); the verifier warns (−0.30).
    size_options: list[dict[str, Any]]
    missing: list[str]  # dims fields still needed, e.g. ["height_mm"]; ["shape"] if unknown
    confidence: float | None  # computed by the verifier (app/verify/confidence.py), never self-reported
    confidence_level: str | None  # high | medium | low
    verifier_feedback: str | None  # what the research agent should fix; None when the check passed
    retry_research: bool  # the verifier sends the scan back to research_agent (at most 2 research rounds)
    # same_page_key(url) → text of the pages candidates quote (the store page, pages the
    # research agent read). Only between the nodes that produce candidates and the verifier,
    # which clears it before human_confirm, so it never reaches a checkpoint.
    source_texts: dict[str, str]
    research_rounds: int
    research_log: ResearchLog  # every research round's searches, reads and renders so far
    # The product's category_norms id from the verifier's classifier (app/rag/norms.py), or
    # "unknown"; set once per scan so later research rounds don't classify again.
    category_id: str
    # Look for a confirmed result by identifier after parse_structured (app/rag/confirmations.py).
    # ScanService sets it (False on a rescan); missing (graph tests) means don't look.
    use_past: bool
    # The confirmed result this scan reuses: confirmation_id, confirmed_at (ISO), match ("url" or
    # "identifier"), identifier, source_method, source_url. None: found the usual way.
    recalled: dict[str, Any] | None
    confirmed: Dims | None
    fitbox_glb: bytes | None  # between build_fitbox and publish; publish clears it
    fitbox_url: str | None
    # False when the daily AI budget is used up: deterministic steps only. ScanService
    # always sets it; a missing value (graph tests) means allowed.
    llm_allowed: bool
    usage: ScanUsage  # model use so far: tokens, cost, time (app/budget/scan.py)
