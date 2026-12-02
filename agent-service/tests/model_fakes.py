"""Synthetic textured GLBs and fakes for the 3D model tests: no network, no GPU."""

import asyncio
import io

import httpx
import numpy as np
import trimesh
from PIL import Image
from trimesh.visual import TextureVisuals
from trimesh.visual.material import PBRMaterial

from app.storage.supabase import StorageError
from app.tools.safe_fetch import BytesResult


def texture(size: int = 64, alpha: bool = False, noisy: bool = False) -> Image.Image:
    """A small RGB(A) image; noisy ones don't compress, to test the size limits."""
    rng = np.random.default_rng(7)
    channels = 4 if alpha else 3
    if noisy:
        pixels = rng.integers(0, 256, (size, size, channels), dtype=np.uint8)
    else:
        pixels = np.full((size, size, channels), 180, dtype=np.uint8)
        pixels[: size // 2, :, 0] = 40
    if alpha:
        pixels[..., 3] = 255
        pixels[0, 0, 3] = 10  # one see-through pixel
    return Image.fromarray(pixels, "RGBA" if alpha else "RGB")


def textured_box(extents=(1.0, 0.5, 0.25), image: Image.Image | None = None, textured: bool = True) -> trimesh.Trimesh:
    """A box with UVs and a PBR base-colour texture; extents are (x, y, z) in metres."""
    mesh = trimesh.creation.box(extents=extents)
    uv = (mesh.vertices[:, [0, 1]] - mesh.vertices[:, [0, 1]].min(axis=0)) / np.ptp(mesh.vertices[:, [0, 1]], axis=0)
    material = PBRMaterial(baseColorTexture=(image or texture()) if textured else None, baseColorFactor=[255, 255, 255, 255])
    mesh.visual = TextureVisuals(uv=uv, material=material)
    return mesh


def glb(mesh: trimesh.Trimesh, webp: bool = False, transform: np.ndarray | None = None) -> bytes:
    """Export like the Space does (webp=True puts textures under EXT_texture_webp)."""
    scene = trimesh.Scene()
    scene.add_geometry(mesh, transform=transform)
    return scene.export(file_type="glb", extension_webp=webp)


def load(data: bytes) -> trimesh.Scene:
    return trimesh.load(io.BytesIO(data), file_type="glb", force="scene")


def model_glb(extents=(1.0, 0.5, 0.25)) -> bytes:
    """A Space-like GLB: textured, WebP textures."""
    return glb(textured_box(extents), webp=True)


def png(size: int = 800) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (size, size), (250, 250, 250)).save(buffer, format="PNG")
    return buffer.getvalue()


async def fetch(url: str, client: httpx.AsyncClient, max_bytes: int) -> BytesResult:
    return BytesResult(url=url, status=200, content_type="image/png", body=png())


class FakeFiles:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.upload_errors: list[Exception] = []
        self.download_errors: list[Exception] = []
        self.missing_status = 400  # what Supabase answers for a missing public file

    async def upload(self, path: str, data: bytes, on_retry) -> str:
        if self.upload_errors:
            raise self.upload_errors.pop(0)
        self.files[path] = data
        return f"https://storage.test/models/{path}"

    async def download(self, path: str, on_retry) -> bytes:
        if self.download_errors:
            raise self.download_errors.pop(0)
        if path not in self.files:
            raise StorageError("missing", status=self.missing_status)
        return self.files[path]


class FakeProvider:
    name = "fake"

    def __init__(self, extents=(1.0, 0.5, 0.25), error: Exception | None = None, gate: asyncio.Event | None = None):
        self.extents, self.error, self.gate = extents, error, gate
        self.images: list[bytes] = []
        self.running = 0
        self.most_at_once = 0

    async def generate(self, image: bytes) -> bytes:
        self.images.append(image)
        self.running += 1
        self.most_at_once = max(self.most_at_once, self.running)
        try:
            if self.gate is not None:
                await self.gate.wait()
            if self.error is not None:
                raise self.error
            return model_glb(self.extents)
        finally:
            self.running -= 1
