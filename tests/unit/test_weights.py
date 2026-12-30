from app.api.routes import weights


def test_waste_is_purge_tower_and_supports():
    waste = {"total_mm": 100, "tower_mm": 10, "purged_mm": 5, "features_mm": {"Support": 5, "Outer wall": 80, "Prime tower": 10}}
    assert weights.waste_fraction(waste) == 0.2
    assert weights.waste_fraction({}) == 0.0


def test_write_sends_totals_in_grams(monkeypatch):
    from types import SimpleNamespace as NS

    sent = []
    monkeypatch.setattr(weights.writeback, "require_writes_allowed", lambda cfg, db: None)
    monkeypatch.setattr(weights, "preview", lambda db, cfg, pid: {"missing": [], "variants": [{"id": 2, "total_g": 42.5}]})
    monkeypatch.setattr(weights.synchronisation, "make_client",
                        lambda cfg: NS(execute=lambda q, v: sent.append(v) or {"productVariantsBulkUpdate": {"userErrors": []}}))
    variant = NS(shopify_gid="gid://v/2", weight_value=None, weight_unit=None)
    rows = {weights.Variant: variant, weights.Product: NS(shopify_gid="gid://p/1")}
    db = NS(get=lambda model, i: rows[model], commit=lambda: None)
    assert weights.write(1, db, NS(shopify=None)) == {"written": 1}
    assert sent[0]["variants"][0]["inventoryItem"]["measurement"]["weight"] == {"value": 42.5, "unit": "GRAMS"}
    assert variant.weight_unit == "GRAMS"
