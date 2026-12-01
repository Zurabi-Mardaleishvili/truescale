"""read_dimension_diagram: the research agent's vision tool (plan section 3.3, stretch), behind ENABLE_DIAGRAM_READER.

The reader itself (download, downscale, one Sonnet vision call) is in
app/llm/diagram.py. This module is the agent's side: the tool schema, which
images it may read and how often, and the tool_result the agent sees.

Our server downloads the image, so the agent can't point it anywhere: it may
read only the store page's own photos (given in its user message) or an image
URL printed in the text of a page it read in this run (like web_fetch, which
only opens URLs already in the conversation). Each image is read once per run;
reads are capped per scan (MAX_READS, across research rounds) and each also
counts as a tool call and a Claude call in the scan's caps (plan 3.8).
"""

from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from app.llm.diagram import DiagramError, DiagramReading
from app.tools.render_tool import ToolOutput
from app.tools.urls import same_page_key

TOOL_NAME = "read_dimension_diagram"
MAX_READS = 3  # per scan

READ_DIAGRAM_TOOL: dict[str, Any] = {
    "name": TOOL_NAME,
    "description": (
        "Read the sizes printed on one product image: a dimension drawing, a technical sketch, or an "
        "infographic with measure lines. Returns the values read (converted to mm), the printed text, "
        "and the evidence quote to report. It accepts only the store's product photos listed in the "
        "user message and image URLs that appear in a page you read. Each read is a vision call: use "
        "it when text sources haven't given the size, on the images most likely to be drawings."
    ),
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {"image_url": {"type": "string", "description": "The image's full https URL."}},
        "required": ["image_url"],
        "additionalProperties": False,
    },
}

# (image URL, product description, time limit in s) → the reading; raises DiagramError or TimeoutError.
DiagramReader = Callable[[str, str | None, float], Awaitable[DiagramReading]]


@dataclass(frozen=True)
class DiagramCall:
    """One tool call's outcome: what the agent sees, the reading if there was one, and any billed usage."""

    output: ToolOutput
    reading: DiagramReading | None = None
    error_usage: Any = None  # CallUsage of a billed call that gave no answer


@dataclass
class DiagramTool:
    """One per research run. `store_images`: the store page's photos; `page_texts` finds images in read pages."""

    reader: DiagramReader
    store_images: frozenset[str]
    store_url: str
    max_reads: int = MAX_READS
    read_before: int = 0  # reads in earlier rounds of this scan
    readings: dict[str, DiagramReading] = field(default_factory=dict)  # same_page_key(image) → reading
    pages: dict[str, str] = field(default_factory=dict)  # image URL → the page it is on
    calls: int = 0

    @classmethod
    def for_scan(cls, reader: DiagramReader, images: Iterable[str], store_url: str, read_before: int = 0) -> "DiagramTool":
        return cls(reader, frozenset(same_page_key(u) for u in images if u), store_url, read_before=read_before)

    @property
    def reads_left(self) -> int:
        return max(0, self.max_reads - self.read_before - self.calls)

    def host_page(self, url: str, page_texts: Mapping[str, str]) -> str | None:
        """The page the image is on: the store page for its own photos, else a read page whose text prints the URL."""
        if same_page_key(url) in self.store_images:
            return self.store_url
        return next((page for page, text in page_texts.items() if url in text), None)

    async def __call__(self, url: str, product: str | None, page_texts: Mapping[str, str], timeout_s: float) -> DiagramCall:
        url = url.strip()
        if (done := self.readings.get(same_page_key(url))) is not None:
            return DiagramCall(ToolOutput(format_reading(done, again=True)), done)
        if not url.lower().startswith("https://"):
            return DiagramCall(ToolOutput("read_dimension_diagram only reads https image URLs.", is_error=True))
        page = self.host_page(url, page_texts)
        if page is None:
            return DiagramCall(ToolOutput(
                "read_dimension_diagram only reads the store's product photos listed in the user message, or an "
                "image URL that appears in a page you read.", is_error=True))
        if self.reads_left <= 0:
            return DiagramCall(ToolOutput(f"No image reads are left for this product (at most {self.max_reads}).", is_error=True))
        self.calls += 1
        try:
            reading = await self.reader(url, product, timeout_s)
        except DiagramError as exc:
            return DiagramCall(ToolOutput(f"Couldn't read the image: {exc}.", is_error=True),
                               error_usage=getattr(exc, "usage", None))
        self.readings[same_page_key(url)] = reading
        self.pages[url] = page
        return DiagramCall(ToolOutput(format_reading(reading)), reading)


def format_reading(reading: DiagramReading, again: bool = False) -> str:
    """The tool_result text: what was read and exactly how to report it."""
    head = "(You read this image already.)\n" if again else ""
    if not reading.is_drawing:
        return f"{head}No sizes are printed on {reading.image_url}: it is not a dimension drawing."
    printed = "\n".join(f"  {line}" for line in reading.text.splitlines())
    lines = [f"{head}Printed on {reading.image_url}:", printed]
    if not reading.candidates:
        lines.append("No overall size of the product could be read from it.")
    else:
        values = ", ".join(f"{c['axis']} {c['value_mm']:g} mm" for c in reading.candidates)
        unit = reading.candidates[0].get("unit", "mm")
        lines += [
            f"Overall size read: {values} (shape {reading.shape}).",
            "To use it, report one candidate with method \"diagram\", source_url exactly this image URL, "
            f"unit \"{unit}\", shape \"{reading.shape}\", and evidence exactly: {reading.evidence}",
        ]
    if not reading.unit_printed:
        lines.append("No unit is printed on the image: the unit was assumed.")
    if reading.several_variants:
        lines.append("The image gives sizes for several products or variants: use match \"exact\" only if it "
                     "names this product's variant, otherwise \"uncertain\".")
    if reading.dropped:
        lines.append(f"Left out (the value isn't the printed number): {'; '.join(reading.dropped)}")
    if reading.note:
        lines.append(f"Reader's note: {reading.note}")
    return "\n".join(lines)
