"""The provider interface: one product photo in, one GLB out.

Today the only implementation is a Hugging Face Space (hf_space.py). A paid
provider later implements the same Protocol and raises ProviderError with a
user-facing reason; nothing else changes.
"""

from typing import Protocol

# One-line reasons shown on the result page (after "3D model unavailable: ").
QUOTA = "Hugging Face GPU quota used up for today"
BUSY = "3D service is busy, try again later"
UNAVAILABLE = "3D service unavailable"
REJECTED_TOKEN = "3D service rejected the Hugging Face token"
TOO_SLOW = "3D generation took too long"
FAILED = "3D service failed"


class ProviderError(Exception):
    """Generation failed; `reason` is safe to show to the user (no URLs, tokens or stack traces)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ModelProvider(Protocol):
    name: str

    async def generate(self, image: bytes) -> bytes:
        """Return GLB bytes for the product in `image`; raise ProviderError on failure."""
        ...
