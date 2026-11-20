"""Haiku extraction of dimensions from cleaned page text (plan sections 3.2 and 3.5: base 0.70).

A stub for now. parse_structured calls it only when the platform, structured
data and regex steps found no dimensions at all. The real version will call
claude-haiku-5-5 on the trimmed page text, within the per-scan caps and the
daily budget (plan section 3.8), and return Dimensions with method "llm".
"""

from app.tools.jsonld import Dimension

ENABLED = False  # flips to True when the Haiku call is implemented


async def extract_dimensions(text: str) -> list[Dimension]:
    """No dimensions until the Haiku call exists."""
    return []
