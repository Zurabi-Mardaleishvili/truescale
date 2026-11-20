"""Fit Box GLBs (plan section 11, "First task").

Millimetres in, glTF out: metres, Y-up, origin at the bottom centre so the
box sits on the floor in AR. The material is semi-transparent so viewers
see their room through the box.
"""

import math
from collections.abc import Mapping
from typing import Any

import numpy as np
import trimesh
from trimesh.visual.material import PBRMaterial

MM_PER_M = 1000.0
MAX_DIMENSION_MM = 50_000.0  # 50 m: anything bigger is a parsing error, not furniture
CYLINDER_SECTIONS = 64  # a multiple of 4, so the bounds equal the diameter exactly


def _material() -> PBRMaterial:
    return PBRMaterial(
        baseColorFactor=[0.1, 0.55, 1.0, 0.35],
        alphaMode="BLEND",
        doubleSided=True,
    )


def _check_dimension(name: str, value_mm: float) -> None:
    if not math.isfinite(value_mm) or not 0 < value_mm <= MAX_DIMENSION_MM:
        raise ValueError(f"{name} must be between 0 and {MAX_DIMENSION_MM:.0f} mm")


def _to_glb(mesh: trimesh.Trimesh) -> bytes:
    mesh.visual = trimesh.visual.TextureVisuals(material=_material())
    return mesh.export(file_type="glb")


def build_box_glb(length_mm: float, width_mm: float, height_mm: float) -> bytes:
    """Length runs along X, width along Z, height along Y."""
    for name, value in (("length_mm", length_mm), ("width_mm", width_mm), ("height_mm", height_mm)):
        _check_dimension(name, value)
    extents = [length_mm / MM_PER_M, height_mm / MM_PER_M, width_mm / MM_PER_M]
    mesh = trimesh.creation.box(extents=extents)
    mesh.apply_translation([0, extents[1] / 2, 0])
    return _to_glb(mesh)


def build_cylinder_glb(diameter_mm: float, height_mm: float) -> bytes:
    """An upright cylinder: its axis runs along Y."""
    _check_dimension("diameter_mm", diameter_mm)
    _check_dimension("height_mm", height_mm)
    radius, height = diameter_mm / (2 * MM_PER_M), height_mm / MM_PER_M
    mesh = trimesh.creation.cylinder(radius=radius, height=height, sections=CYLINDER_SECTIONS)
    # trimesh cylinders run along Z; rotate so they stand upright along Y.
    mesh.apply_transform(trimesh.transformations.rotation_matrix(-np.pi / 2, [1, 0, 0]))
    mesh.apply_translation([0, height / 2, 0])
    return _to_glb(mesh)


def build_fitbox_glb(dims: Mapping[str, Any]) -> bytes:
    """A box or cylinder GLB from {"shape": ..., "<axis>_mm": ...} (the graph's Dims)."""
    shape = dims.get("shape")
    if shape == "box":
        return build_box_glb(dims["length_mm"], dims["width_mm"], dims["height_mm"])
    if shape == "cylinder":
        return build_cylinder_glb(dims["diameter_mm"], dims["height_mm"])
    raise ValueError(f"Unknown Fit Box shape: {shape!r}")
