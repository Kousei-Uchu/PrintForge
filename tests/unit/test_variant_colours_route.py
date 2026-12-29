"""What JointLab is told about a product's variant colours."""
from app.api.routes import jointlab as routes


def test_variant_colours_match_what_the_render_swaps(monkeypatch):
    model = {"file_filaments": [{"number": 1, "colour": "#00FF00FF"}],
             "variants": [{"title": "Red", "paint_colours": [{"paint_filament": 1, "filament": {"colour_hex": "#FF0000"}}]}]}
    monkeypatch.setattr(routes.assisted, "model_dict", lambda db, product_id: model)
    assert routes.variant_colours(7, None)["variants"] == [{"title": "Red", "swaps": [["#00ff00", "#ff0000"]]}]
