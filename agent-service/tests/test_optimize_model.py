import pytest
import trimesh
from trimesh.visual import TextureVisuals
from trimesh.visual.material import PBRMaterial

from app.geometry import optimize_model as om
from app.geometry.scale_model import ModelRejected, load_model
from tests.glb_io import read_glb
from tests.model_fakes import glb, texture, textured_box


def scene_with(image) -> trimesh.Scene:
    return load_model(glb(textured_box(image=image), webp=True))


def textures(scene: trimesh.Scene):
    return [g.visual.material.baseColorTexture for g in scene.geometry.values()]


def test_large_textures_are_capped_at_2048_px():
    scene = scene_with(texture(3000))
    data = om.export_glb(scene)
    assert all(max(t.size) <= 2048 for t in textures(load_model(data)))


def test_opaque_base_colour_becomes_jpeg():
    image = om.encode_texture(texture(64), om.FIRST_PASS, keep_alpha=True)
    assert image.format == "JPEG"


def test_base_colour_with_real_alpha_stays_png():
    image = om.encode_texture(texture(64, alpha=True), om.FIRST_PASS, keep_alpha=True)
    assert image.format == "PNG"


def test_normal_maps_stay_lossless():
    image = om.encode_texture(texture(64), om.FIRST_PASS, lossless=True)
    assert image.format == "PNG"


def test_exported_images_are_only_jpeg_or_png():
    mesh = textured_box()
    mesh.visual = TextureVisuals(
        uv=mesh.visual.uv,
        material=PBRMaterial(baseColorTexture=texture(), metallicRoughnessTexture=texture(), normalTexture=texture()),
    )
    data = om.export_glb(load_model(glb(mesh, webp=True)))
    tree, _ = read_glb(data)
    assert {i["mimeType"] for i in tree["images"]} <= {"image/jpeg", "image/png"}
    assert "webp" not in str(tree).lower() and "ktx" not in str(tree).lower()


def test_over_the_target_size_a_smaller_pass_runs(monkeypatch):
    monkeypatch.setattr(om, "TARGET_BYTES", 200_000)
    scene = scene_with(texture(2048, noisy=True))
    data = om.export_glb(scene)
    assert all(max(t.size) <= om.SMALLER_PASS.max_px for t in textures(load_model(data)))


def test_over_the_hard_limit_it_is_refused(monkeypatch):
    monkeypatch.setattr(om, "TARGET_BYTES", 10_000)
    monkeypatch.setattr(om, "MAX_BYTES", 20_000)
    with pytest.raises(ModelRejected, match="too large"):
        om.export_glb(scene_with(texture(1024, noisy=True)))


def test_too_many_faces_is_refused(monkeypatch):
    monkeypatch.setattr(om, "MAX_FACES", 10)
    with pytest.raises(ModelRejected, match="too detailed"):
        om.export_glb(scene_with(texture()))


def test_a_small_model_is_under_the_target():
    data = om.export_glb(scene_with(texture(512)))
    assert len(data) < om.TARGET_BYTES
