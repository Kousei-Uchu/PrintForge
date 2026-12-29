"""An uploaded JointLab scene is checked before anything is stored or run."""
import base64
import hashlib
import json
import time
from types import SimpleNamespace

import pytest

from app.core.exceptions import InvalidOperationError, NotFoundError
from app.services.render import jointlab_render

GLB = b"glTF test bytes"


def _scene(**model):
    return json.dumps({"format": "jointlab-scene", "version": 1,
                       "model": {"file": "model.glb", "sha256": hashlib.sha256(GLB).hexdigest(), **model}})


def test_save_ignores_the_uploaded_path(tmp_path):
    folder = jointlab_render.save(SimpleNamespace(data_dir=tmp_path), _scene(file="../../x"), base64.b64encode(GLB).decode())
    assert json.loads((folder / "scene.json").read_text())["model"]["file"] == "model.glb"


@pytest.mark.parametrize("scene,glb", [("{}", GLB), ("not json", GLB), (_scene(sha256="0" * 64), GLB), (_scene(), b"other")])
def test_save_refuses_wrong_files(tmp_path, scene, glb):
    with pytest.raises(InvalidOperationError):
        jointlab_render.save(SimpleNamespace(data_dir=tmp_path), scene, base64.b64encode(glb).decode())
    assert not list(tmp_path.iterdir())


def test_image_refuses_other_paths(tmp_path):
    with pytest.raises(NotFoundError):
        jointlab_render.image(SimpleNamespace(data_dir=tmp_path), "../..")


def test_a_second_render_waits_its_turn(tmp_path, monkeypatch):
    ran = []
    monkeypatch.setattr(jointlab_render.builder, "blender_exe", lambda cfg: "blender")
    monkeypatch.setattr(jointlab_render.builder, "run_blender",
                        lambda exe, spec, *a, **k: (ran.append(spec), (spec.parent / "render.png").write_bytes(b"png")))
    cfg = SimpleNamespace(data_dir=tmp_path)
    for name in ("red", "blue"):
        jointlab_render.start(cfg, _scene(), base64.b64encode(GLB).decode(), 8, name)
    jointlab_render._queue.join()
    assert len(ran) == 2
    assert {r["state"] for r in jointlab_render.listing(cfg)} == {"done"}

    # the same pose asked for at another quality is its own render
    args = (cfg, _scene(), base64.b64encode(GLB).decode())
    monkeypatch.setattr(jointlab_render.builder, "run_blender",
                        lambda exe, spec, *a, **k: (time.sleep(.2), (spec.parent / "render.png").write_bytes(b"png")))
    assert jointlab_render.start(*args, 32, "green") != jointlab_render.start(*args, 128, "green")
    jointlab_render._queue.join()
