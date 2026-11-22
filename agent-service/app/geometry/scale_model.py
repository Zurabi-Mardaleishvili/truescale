"""Fit a generated 3D model to the confirmed size (the auto 3D feature, app/model3d/).

Same conventions as fitbox.py: metres, Y-up, length along X, height along Y,
width along Z (for cylinders, the diameter on X and Z), base at y = 0, centred
on X and Z. Each axis is scaled on its own so the bounding box matches the
confirmed size exactly; the "stretch" says how far that bent the model's own
proportions, and too much stretch means the generated shape is wrong.
"""

import io
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np
import trimesh
from trimesh.visual.material import PBRMaterial, SimpleMaterial

from app.geometry.fitbox import MAX_DIMENSION_MM, MM_PER_M

MODEL_UP = "y"  # glTF is Y-up by spec, and TRELLIS.2 exports glTF
STRETCH_WARN = 0.15  # above this, a warning in the trace
STRETCH_MAX = 0.25  # above this, the model isn't published
MIN_EXTENT_M = 1e-6
YAW_MIN_GAIN = 0.01  # rotate to the tighter footprint only if it's at least 1% smaller

WRONG_PROPORTIONS = "the generated shape doesn't match the product's proportions"


class ModelRejected(ValueError):
    """The model can't be published; str(error) is the one-line reason shown to the user."""


@dataclass(frozen=True)
class Stretch:
    """How much each axis had to bend beyond a uniform scale (0.10 = 10%)."""

    x: float
    y: float
    z: float

    @property
    def max(self) -> float:
        return max(self.x, self.y, self.z)

    @property
    def warn(self) -> bool:
        return self.max > STRETCH_WARN

    def as_dict(self) -> dict[str, float]:
        return {"x": round(self.x, 3), "y": round(self.y, 3), "z": round(self.z, 3)}


# --- loading -------------------------------------------------------------------


def has_texture(mesh: trimesh.Trimesh) -> bool:
    material = getattr(mesh.visual, "material", None)
    if isinstance(material, PBRMaterial):
        return material.baseColorTexture is not None
    if isinstance(material, SimpleMaterial):
        return material.image is not None
    return False


def load_model(data: bytes) -> trimesh.Scene:
    """Load a GLB as a scene of meshes with node transforms baked in; reject unusable models."""
    try:
        # trimesh reads TRELLIS.2's WebP textures (EXT_texture_webp); export_glb re-encodes them.
        loaded = trimesh.load(io.BytesIO(data), file_type="glb", force="scene")
    except Exception as exc:  # trimesh raises many types on corrupt files
        raise ModelRejected("the 3D model file couldn't be read") from exc
    meshes = [g for g in loaded.dump() if isinstance(g, trimesh.Trimesh) and len(g.faces)]
    if not meshes:
        raise ModelRejected("the 3D model is empty")
    if not any(has_texture(mesh) for mesh in meshes):
        raise ModelRejected("the 3D model has no textures")
    return trimesh.Scene(meshes)


# --- fitting -------------------------------------------------------------------


def target_extents_m(dims: Mapping[str, Any]) -> np.ndarray:
    """[x, y, z] in metres: box (length, height, width); cylinder (diameter, height, diameter)."""
    shape = dims.get("shape")
    if shape == "box":
        values = (dims["length_mm"], dims["height_mm"], dims["width_mm"])
    elif shape == "cylinder":
        values = (dims["diameter_mm"], dims["height_mm"], dims["diameter_mm"])
    else:
        raise ValueError(f"Unknown shape: {shape!r}")
    for value in values:
        if not math.isfinite(value) or not 0 < value <= MAX_DIMENSION_MM:
            raise ValueError(f"dimensions must be between 0 and {MAX_DIMENSION_MM:.0f} mm")
    return np.array(values, dtype=float) / MM_PER_M


def _vertices(scene: trimesh.Scene) -> np.ndarray:
    return np.vstack([g.vertices for g in scene.geometry.values()])


def _yaw_matrix(rotation_2d: np.ndarray) -> np.ndarray:
    """A rotation about Y from a 2D rotation acting on (x, z)."""
    matrix = np.eye(4)
    matrix[0, 0], matrix[0, 2] = rotation_2d[0, 0], rotation_2d[0, 1]
    matrix[2, 0], matrix[2, 2] = rotation_2d[1, 0], rotation_2d[1, 1]
    return matrix


def yaw_alignment(points_xz: np.ndarray) -> np.ndarray:
    """A rotation about Y that squares the footprint up and puts its long side on X."""
    rotation = np.eye(2)
    current = np.ptp(points_xz, axis=0)
    transform, rectangle = trimesh.bounds.oriented_bounds_2D(points_xz)
    candidate = transform[:2, :2]
    if np.linalg.det(candidate) > 0 and np.prod(rectangle) < np.prod(current) * (1 - YAW_MIN_GAIN):
        rotation, current = candidate, np.asarray(rectangle, dtype=float)
    if current[1] > current[0]:  # the long side is on Z: turn a quarter
        rotation = np.array([[0.0, 1.0], [-1.0, 0.0]]) @ rotation
    return _yaw_matrix(rotation)


def _apply(scene: trimesh.Scene, matrix: np.ndarray) -> None:
    for geometry in scene.geometry.values():
        geometry.apply_transform(matrix)


def stretch_for(raw_extents: np.ndarray, target_extents: np.ndarray) -> Stretch:
    """Each axis's scale factor against the median of the three.

    The median is the scale two axes agree on, so a model 20% too tall for its
    footprint reads as 20% on Y and 0 on X and Z.
    """
    factors = target_extents / raw_extents
    reference = float(np.median(factors))
    x, y, z = (abs(f / reference - 1) for f in factors)
    return Stretch(x=x, y=y, z=z)


def scale_to_dims(scene: trimesh.Scene, dims: Mapping[str, Any]) -> tuple[trimesh.Scene, Stretch]:
    """Turn, scale and place the model in place so its box is the confirmed size.

    Raises ModelRejected if the shape needs more than STRETCH_MAX on any axis.
    """
    target = target_extents_m(dims)
    if dims.get("shape") == "box":  # a cylinder's footprint is round: any yaw is fine
        _apply(scene, yaw_alignment(_vertices(scene)[:, [0, 2]]))
    raw = np.ptp(_vertices(scene), axis=0)
    if np.any(raw < MIN_EXTENT_M):
        raise ModelRejected("the 3D model is flat")
    stretch = stretch_for(raw, target)
    if stretch.max > STRETCH_MAX:
        raise ModelRejected(WRONG_PROPORTIONS)
    scale = np.eye(4)
    scale[:3, :3] = np.diag(target / raw)
    _apply(scene, scale)
    lower, upper = scene.bounds
    centre = (lower + upper) / 2
    _apply(scene, trimesh.transformations.translation_matrix([-centre[0], -lower[1], -centre[2]]))
    return scene, stretch
