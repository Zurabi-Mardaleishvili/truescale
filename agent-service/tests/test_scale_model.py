import numpy as np
import pytest
import trimesh

from app.geometry.optimize_model import export_glb
from app.geometry.scale_model import (
    STRETCH_MAX,
    WRONG_PROPORTIONS,
    ModelRejected,
    has_texture,
    load_model,
    scale_to_dims,
    stretch_for,
    target_extents_m,
)
from tests.glb_io import read_glb, write_glb
from tests.model_fakes import glb, load, model_glb, textured_box

TOLERANCE_M = 0.001  # 1 mm


def assert_fits(scene: trimesh.Scene, x_m: float, y_m: float, z_m: float) -> None:
    lower, upper = scene.bounds
    np.testing.assert_allclose(upper - lower, [x_m, y_m, z_m], atol=TOLERANCE_M)
    assert lower[1] == pytest.approx(0, abs=TOLERANCE_M), "base must sit at y = 0"
    centre = (upper + lower) / 2
    assert centre[0] == pytest.approx(0, abs=TOLERANCE_M)
    assert centre[2] == pytest.approx(0, abs=TOLERANCE_M)


BOX = {"shape": "box", "length_mm": 1100, "width_mm": 270, "height_mm": 520}


# --- loading -------------------------------------------------------------------


def test_glb_round_trip_keeps_json_and_buffers():
    data = glb(textured_box())
    tree, binary = read_glb(data)
    assert read_glb(write_glb(tree, binary)) == (tree, binary)


def test_space_style_webp_textures_load():
    data = model_glb()
    tree, _ = read_glb(data)
    assert "EXT_texture_webp" in tree["extensionsRequired"]  # like TRELLIS.2's export
    assert all(has_texture(g) for g in load_model(data).geometry.values())


def test_rejects_an_untextured_model():
    with pytest.raises(ModelRejected, match="no textures"):
        load_model(glb(textured_box(textured=False)))


def test_rejects_an_empty_model():
    empty = write_glb({"asset": {"version": "2.0"}, "scenes": [{"nodes": []}], "scene": 0}, b"")
    with pytest.raises(ModelRejected, match="empty"):
        load_model(empty)


def test_rejects_garbage():
    with pytest.raises(ModelRejected, match="couldn't be read"):
        load_model(b"glTF" + b"\x00" * 40)


def test_node_transforms_are_baked_in():
    moved = trimesh.transformations.translation_matrix([5, 5, 5])
    scene = load_model(glb(textured_box(), transform=moved))
    np.testing.assert_allclose(scene.bounds.mean(axis=0), [5, 5, 5], atol=1e-6)


# --- fitting -------------------------------------------------------------------


def test_box_fits_within_a_millimetre_and_sits_on_the_floor():
    scene, stretch = scale_to_dims(load_model(model_glb((1.0, 0.5, 0.25))), BOX)
    assert_fits(scene, 1.1, 0.52, 0.27)
    assert stretch.max < 0.1


def test_cylinder_uses_the_diameter_on_both_horizontal_axes():
    dims = {"shape": "cylinder", "diameter_mm": 650, "height_mm": 450}
    mesh = textured_box((0.6, 0.4, 0.6))
    scene, stretch = scale_to_dims(load_model(glb(mesh, webp=True)), dims)
    assert_fits(scene, 0.65, 0.45, 0.65)
    assert stretch.x == pytest.approx(stretch.z)


def test_long_side_is_turned_onto_the_length_axis():
    # Generated with its long side along Z: it's turned a quarter, not squashed.
    scene, stretch = scale_to_dims(load_model(model_glb((0.25, 0.5, 1.0))), BOX)
    assert_fits(scene, 1.1, 0.52, 0.27)
    assert stretch.max < 0.1


def test_a_model_generated_at_an_angle_is_squared_up():
    turn = trimesh.transformations.rotation_matrix(np.radians(30), [0, 1, 0])
    scene, stretch = scale_to_dims(load_model(glb(textured_box((1.0, 0.5, 0.25)), webp=True, transform=turn)), BOX)
    assert_fits(scene, 1.1, 0.52, 0.27)
    assert stretch.max < 0.1, "squared up, the proportions match; left at 30° they wouldn't"


def test_stretch_is_measured_per_axis():
    stretch = stretch_for(np.array([1.0, 1.0, 1.0]), np.array([2.0, 2.0, 2.0]))
    assert stretch.max == pytest.approx(0)  # a uniform scale doesn't stretch anything
    stretch = stretch_for(np.array([1.0, 1.0, 1.0]), np.array([1.2, 1.0, 1.0]))
    assert (stretch.x, stretch.y, stretch.z) == pytest.approx((0.2, 0, 0))


def test_moderate_stretch_is_published_with_a_warning():
    # The model is 20% too tall for its footprint.
    scene, stretch = scale_to_dims(load_model(model_glb((1.1, 0.52 * 1.2, 0.27))), BOX)
    assert_fits(scene, 1.1, 0.52, 0.27)
    assert stretch.warn
    assert (stretch.x, stretch.y, stretch.z) == pytest.approx((0, 1 - 1 / 1.2, 0), abs=0.01)
    assert stretch.max <= STRETCH_MAX


def test_too_much_stretch_is_refused():
    with pytest.raises(ModelRejected, match=WRONG_PROPORTIONS):
        scale_to_dims(load_model(model_glb((1.1, 0.52 * 2, 0.27))), BOX)


def test_textures_survive_scaling_and_export():
    scene, _ = scale_to_dims(load_model(model_glb()), BOX)
    data = export_glb(scene)
    tree, _ = read_glb(data)
    assert "EXT_texture_webp" not in str(tree)
    assert {image["mimeType"] for image in tree["images"]} <= {"image/jpeg", "image/png"}
    reloaded = load_model(data)
    assert all(has_texture(g) for g in reloaded.geometry.values())
    assert_fits(reloaded, 1.1, 0.52, 0.27)


@pytest.mark.parametrize("dims", [{"shape": "box", "length_mm": 0, "width_mm": 1, "height_mm": 1}, {"shape": "pyramid"}])
def test_bad_dims_are_refused(dims):
    with pytest.raises(ValueError):
        target_extents_m(dims)
