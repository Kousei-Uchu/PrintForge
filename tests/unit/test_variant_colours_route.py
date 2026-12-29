"""What JointLab is told about a product's variant colours."""
from app.api.routes import jointlab as routes


def test_variant_colours_match_what_the_render_swaps(monkeypatch):
    model = {"file_filaments": [{"number": 1, "colour": "#00FF00FF"}],
             "variants": [{"title": "Red", "paint_colours": [{"paint_filament": 1, "filament": {"colour_hex": "#FF0000"}}]}]}
    monkeypatch.setattr(routes.assisted, "model_dict", lambda db, product_id: model)
    assert routes.variant_colours(7, None)["variants"] == [{"title": "Red", "swaps": [["#00ff00", "#ff0000"]]}]


def test_preview_uses_the_picked_colours(monkeypatch):
    import json

    from app.api.routes import assisted as posing

    used = []
    monkeypatch.setattr(posing.svc, "model_dict", lambda db, product_id: {})
    monkeypatch.setattr(posing.jointlab_product, "variant_colours",
                        lambda model: ([("Red", [["#00ff00", "#ff0000"]]), ("Blue", [["#00ff00", "#0000ff"]])], []))
    monkeypatch.setattr(posing.jointlab_render, "start",
                        lambda cfg, scene, *a, **k: used.append(json.loads(scene)["recolour"]) or "id")
    scene = json.dumps({"model": {"source": "forge-p7.3mf"}})
    for picked in (None, "Blue", ""):
        posing.preview_pose(posing.PreviewSceneIn(scene=scene, glb_base64="", variant=picked), None, None)
    assert used == [[["#00ff00", "#ff0000"]], [["#00ff00", "#0000ff"]], []]
