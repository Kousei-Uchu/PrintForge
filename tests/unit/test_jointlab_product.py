"""Scenes are matched to a product by the file name JointLab was given."""
import hashlib
import json
import shutil

from app.services.jointlab import product


def test_scenes_of_one_product(tmp_path, monkeypatch):
    monkeypatch.setattr(product.jointlab, "home", lambda _: tmp_path)
    for folder, source in (("mine", "forge-p3.3mf"), ("other", "forge-p30.3mf")):
        (tmp_path / "scenes" / folder).mkdir(parents=True)
        (tmp_path / "scenes" / folder / "model.glb").write_bytes(b"glb")
        model = {"source": source, "sha256": hashlib.sha256(b"glb").hexdigest()}
        (tmp_path / "scenes" / folder / "scene.json").write_text(json.dumps({"model": model}))
    assert product.scenes(None, 3) == ["mine"]
    shutil.rmtree(tmp_path / "scenes" / "mine")                       # the pose file still holds it
    assert product.scenes(None, 3) == ["mine"]
    assert product.read_pose(None, 3, "mine")[1] == b"glb"
    product.remove_pose(None, 3, "mine")
    assert product.scenes(None, 3) == []


def test_each_variant_swaps_the_file_colours():
    model = {"file_filaments": [{"number": 1, "colour": "#FFFFFF"}, {"number": 2, "colour": "#000000FF"}],
             "variants": [{"title": "Red", "paint_colours": [{"paint_filament": 1, "filament": {"colour_hex": "#FF0000"}},
                                                             {"paint_filament": 2, "filament": None}]}]}
    assert product.variant_colours(model) == ([("Red", [["#ffffff", "#ff0000"]])], [])
    assert product.variant_colours({}) == ([("", [])], [])
