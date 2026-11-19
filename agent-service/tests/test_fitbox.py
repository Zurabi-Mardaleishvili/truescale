import io
import math

import numpy as np
import pytest
import trimesh

from app.geometry.fitbox import build_box_glb, build_cylinder_glb

TOLERANCE_M = 0.001  # 1 mm


def load_glb(data: bytes) -> trimesh.Scene:
    return trimesh.load(io.BytesIO(data), file_type="glb", force="scene")


def assert_bounds(data: bytes, x_m: float, y_m: float, z_m: float) -> None:
    lower, upper = load_glb(data).bounds
    np.testing.assert_allclose(upper - lower, [x_m, y_m, z_m], atol=TOLERANCE_M)
    assert lower[1] == pytest.approx(0, abs=TOLERANCE_M), "bottom must sit at y = 0"
    centre = (upper + lower) / 2
    assert centre[0] == pytest.approx(0, abs=TOLERANCE_M)
    assert centre[2] == pytest.approx(0, abs=TOLERANCE_M)


@pytest.mark.parametrize("length, width, height", [(1000, 500, 750), (2400, 900, 30), (12, 34, 56)])
def test_box_bounds(length, width, height):
    data = build_box_glb(length, width, height)
    # length along X, height along Y (up), width along Z
    assert_bounds(data, length / 1000, height / 1000, width / 1000)


@pytest.mark.parametrize("diameter, height", [(3050, 760), (500, 1800)])
def test_cylinder_bounds_and_upright(diameter, height):
    data = build_cylinder_glb(diameter, height)
    assert_bounds(data, diameter / 1000, height / 1000, diameter / 1000)


def test_exports_a_glb():
    assert build_box_glb(100, 100, 100)[:4] == b"glTF"


@pytest.mark.parametrize("build", [lambda: build_box_glb(1000, 500, 750), lambda: build_cylinder_glb(500, 500)])
def test_material_is_semi_transparent(build):
    (geometry,) = load_glb(build()).geometry.values()
    material = geometry.visual.material
    assert material.alphaMode == "BLEND"
    assert material.doubleSided is True
    alpha = float(material.baseColorFactor[3])
    if alpha > 1:  # trimesh may store colours as 0-255
        alpha /= 255
    assert alpha == pytest.approx(0.35, abs=0.01)


@pytest.mark.parametrize("bad", [0, -1, math.inf, math.nan, 50_001])
def test_rejects_bad_dimensions(bad):
    with pytest.raises(ValueError):
        build_box_glb(1000, bad, 750)
    with pytest.raises(ValueError):
        build_cylinder_glb(bad, 750)
