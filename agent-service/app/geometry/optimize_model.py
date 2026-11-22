"""Keep generated models light enough for phones and iPhone AR.

Textures are re-encoded as JPEG or PNG (never WebP or KTX2: iPhone AR converts
the GLB to USDZ, which supports neither) and kept at 2048 px or less. The
triangle count is set at the source (the Space is asked for 100k faces);
decimating here would break the texture coordinates, so it's only checked.
"""

import io
from dataclasses import dataclass

import trimesh
from PIL import Image
from trimesh.visual.material import PBRMaterial, SimpleMaterial

from app.geometry.scale_model import ModelRejected

MAX_FACES = 150_000  # the Space is asked for 100k; well above that means something's off
TARGET_BYTES = 5 * 1024 * 1024
MAX_BYTES = 15 * 1024 * 1024


@dataclass(frozen=True)
class TexturePass:
    max_px: int
    jpeg_quality: int


FIRST_PASS = TexturePass(max_px=2048, jpeg_quality=85)
SMALLER_PASS = TexturePass(max_px=1024, jpeg_quality=75)  # when the first pass is over TARGET_BYTES

# PBR texture slots, and whether each one may need an alpha channel (base colour only).
_PBR_SLOTS = {
    "baseColorTexture": True,
    "metallicRoughnessTexture": False,
    "occlusionTexture": False,
    "emissiveTexture": False,
}
_LOSSLESS_SLOTS = {"normalTexture"}  # JPEG artefacts show up as bumps


def face_count(scene: trimesh.Scene) -> int:
    return sum(len(g.faces) for g in scene.geometry.values() if isinstance(g, trimesh.Trimesh))


def check_faces(scene: trimesh.Scene) -> None:
    if face_count(scene) > MAX_FACES:
        raise ModelRejected("the 3D model is too detailed")


def uses_alpha(image: Image.Image) -> bool:
    """True if any pixel is not fully opaque."""
    if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
        alpha = image.convert("RGBA").getchannel("A")
        return alpha.getextrema()[0] < 255
    return False


def _reopen(image: Image.Image, fmt: str, **options: object) -> Image.Image:
    """Encode, then decode again so the image's `format` is set: trimesh keeps a JPEG as JPEG
    and writes anything else as PNG."""
    buffer = io.BytesIO()
    image.save(buffer, format=fmt, **options)
    buffer.seek(0)
    result = Image.open(buffer)
    result.load()
    return result


def encode_texture(image: Image.Image, settings: TexturePass, lossless: bool = False, keep_alpha: bool = False) -> Image.Image:
    """Downscale to settings.max_px and re-encode: PNG if lossless or alpha is needed, else JPEG."""
    if max(image.size) > settings.max_px:
        image = image.copy()
        image.thumbnail((settings.max_px, settings.max_px), Image.Resampling.LANCZOS)
    if lossless or (keep_alpha and uses_alpha(image)):
        return _reopen(image, "PNG", optimize=True)
    return _reopen(image.convert("RGB"), "JPEG", quality=settings.jpeg_quality, optimize=True)


def _opaque_factor(material: PBRMaterial) -> bool:
    factor = material.baseColorFactor  # trimesh keeps it as uint8 RGBA
    return factor is None or int(factor[3]) >= 255


def _encode_pbr(material: PBRMaterial, settings: TexturePass) -> None:
    for slot, may_have_alpha in _PBR_SLOTS.items():
        image = getattr(material, slot, None)
        if image is None:
            continue
        encoded = encode_texture(image, settings, keep_alpha=may_have_alpha)
        setattr(material, slot, encoded)
        if slot == "baseColorTexture" and encoded.format == "JPEG" and _opaque_factor(material):
            material.alphaMode = None  # the texture's alpha was all opaque: no transparency sorting
    for slot in _LOSSLESS_SLOTS:
        image = getattr(material, slot, None)
        if image is not None:
            setattr(material, slot, encode_texture(image, settings, lossless=True))


def encode_textures(scene: trimesh.Scene, settings: TexturePass) -> None:
    """Re-encode every texture in the scene, in place."""
    for geometry in scene.geometry.values():
        material = getattr(getattr(geometry, "visual", None), "material", None)
        if isinstance(material, PBRMaterial):
            _encode_pbr(material, settings)
        elif isinstance(material, SimpleMaterial) and material.image is not None:
            material.image = encode_texture(material.image, settings, keep_alpha=True)


def export_glb(scene: trimesh.Scene) -> bytes:
    """GLB bytes with phone-friendly textures; a smaller pass if over 5 MB; refused over 15 MB."""
    check_faces(scene)
    encode_textures(scene, FIRST_PASS)
    data = scene.export(file_type="glb")
    if len(data) > TARGET_BYTES:
        encode_textures(scene, SMALLER_PASS)
        data = scene.export(file_type="glb")
    if len(data) > MAX_BYTES:
        raise ModelRejected("the 3D model is too large")
    return data
