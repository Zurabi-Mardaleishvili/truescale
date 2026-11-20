"""render_page: the research agent's browser tool (plan section 3.3), for the scan's own page only.

The agent reads other sites with Claude's web_fetch server tool, which runs on
Anthropic's side. This tool runs Chromium on our machine, so it is limited to
the page the user pasted (or where it redirected): the agent can't point our
browser anywhere else. Calls are capped per scan, and the text is trimmed
(plan section 3.8).

The schema is in Anthropic's tool format, so it works with the SDK and with
`bind_tools`; the research agent node calls `RenderPageTool` for each tool_use.
"""

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from app.tools.browser import RenderResult
from app.tools.safe_fetch import FetchError
from app.tools.urls import same_page_key

MAX_TEXT_CHARS = 20_000
MAX_CALLS = 2  # per scan

RENDER_PAGE_TOOL: dict[str, Any] = {
    "name": "render_page",
    "description": (
        "Open the product page the user pasted in a headless browser, with specification tabs and "
        "accordions expanded, and return its visible text. Use it when the page's specifications "
        "load with JavaScript or sit in tabs. It only accepts that page's URL; read other pages "
        "with web_fetch."
    ),
    "input_schema": {
        "type": "object",
        "properties": {"url": {"type": "string", "description": "The URL of the product page being scanned."}},
        "required": ["url"],
        "additionalProperties": False,
    },
}


@dataclass(frozen=True)
class ToolOutput:
    content: str
    is_error: bool = False


@dataclass
class RenderPageTool:
    """One per scan. `allowed` holds same_page_key()s of the scan's URL and its final URL."""

    allowed: frozenset[str]
    render: Callable[[str], Awaitable[RenderResult]] | None
    max_calls: int = MAX_CALLS
    calls: list[str] = field(default_factory=list)

    @classmethod
    def for_scan(cls, urls: Iterable[str | None], render: Callable[[str], Awaitable[RenderResult]] | None) -> "RenderPageTool":
        return cls(frozenset(same_page_key(u) for u in urls if u), render)

    def allows(self, url: str) -> bool:
        return same_page_key(url) in self.allowed

    async def __call__(self, url: str) -> ToolOutput:
        if self.render is None:
            return ToolOutput("The browser is switched off on this server.", is_error=True)
        if not self.allows(url):
            return ToolOutput("render_page only opens the product page being scanned; use web_fetch for other pages.", is_error=True)
        if len(self.calls) >= self.max_calls:
            return ToolOutput(f"render_page was already used {self.max_calls} times for this scan.", is_error=True)
        self.calls.append(url)
        try:
            result = await self.render(url)
        except FetchError as exc:
            return ToolOutput(f"The browser couldn't load the page: {exc}", is_error=True)
        return ToolOutput(format_result(result))


def format_result(result: RenderResult) -> str:
    text = result.text.strip()
    trimmed = len(text) > MAX_TEXT_CHARS
    header = f"URL: {result.url}\nHTTP status: {result.status}\nTabs opened: {result.expanded}\n"
    note = f"\n[trimmed to the first {MAX_TEXT_CHARS} characters]" if trimmed else ""
    return f"{header}\n{text[:MAX_TEXT_CHARS]}{note}"
