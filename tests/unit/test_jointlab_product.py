"""Scenes are matched to a product by the file name JointLab was given."""
import json

from app.services.jointlab import product


def test_scenes_of_one_product(tmp_path, monkeypatch):
    monkeypatch.setattr(product.jointlab, "home", lambda _: tmp_path)
    for folder, source in (("mine", "forge-p3.3mf"), ("other", "forge-p30.3mf")):
        (tmp_path / "scenes" / folder).mkdir(parents=True)
        (tmp_path / "scenes" / folder / "scene.json").write_text(json.dumps({"model": {"source": source}}))
    assert product.scenes(None, 3) == ["mine"]
