"""Siddament published hex codes, and catalogue search to draft (D73)."""
from app.services.catalogue import parse


def product(**extra):
    return {"id": 1, "handle": "tool-blue-pctg", "title": "Tool Blue PCTG", "product_type": "PCTG", "tags": [], "options": [{"name": "Title"}],
            "variants": [{"id": 2, "title": "Default Title", "option1": "Default Title", "price": "24.99"}], "images": [], **extra}


def colour(raw):
    cat = parse.build_shopify_catalogue([raw], source="s", label="S", base_url="https://x.example", currency="AUD", region="AU")
    return cat.filaments[0].variants[0].colour


def test_hex_from_description_wins_over_filename():
    raw = product(body_html="<p>Pantone 1 C · #297146</p>", images=[{"src": "https://x/a_007577_man.png"}])
    assert colour(raw).hex == "#297146"


def test_hex_from_filename():
    assert colour(product(images=[{"src": "https://x/Tool_Blue_PCTG_007577_man.png?v=1"}])).hex == "#007577"


def test_no_published_hex_is_left_empty():
    assert colour(product()).hex is None
