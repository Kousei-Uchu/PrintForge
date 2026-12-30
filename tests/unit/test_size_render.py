"""A size scene is rendered in the colours of the variant printed that way."""
import json

import pytest

from app.api.routes import assisted as posing
from app.core.exceptions import InvalidOperationError


def test_only_this_products_size_scene_is_rendered(monkeypatch):
    used = []
    monkeypatch.setattr(posing, "_print_variants", lambda db, cfg, pid: ({"a4-n2": [("Blue", [["#00ff00", "#0000ff"]])]}, []))
    monkeypatch.setattr(posing.jointlab_render, "start", lambda cfg, scene, *a: used.append((json.loads(scene), a[-1])) or "id")

    def ask(source, **extra):
        scene = json.dumps({"model": {"source": source}} | extra)
        posing.render_size(7, posing.SizeSceneIn(scene=scene, glb_base64="", titles="Keyring"), None, None)

    ask("forge-p7-a4-n2.3mf", size={"length": 1, "width": 1, "height": 1})
    assert used[0][0]["recolour"] == [["#00ff00", "#0000ff"]] and used[0][1] == "size p7|Keyring"
    for wrong in (("forge-p8.3mf", {"size": {}}), ("forge-p7.3mf", {})):
        with pytest.raises(InvalidOperationError):
            ask(wrong[0], **wrong[1])
