"""Synthetic performance check (run from the project root: python scripts/perf_check.py [products] [assets]).
Builds a throwaway database with many products/assets/links/stats and times the endpoints the UI calls on every page load.
Numbers are for THIS machine and synthetic data; they say nothing about a real multi-TB library."""
import sys, time, tempfile, random, hashlib
from decimal import Decimal
from fastapi.testclient import TestClient
from app.core.config import AppConfig
from app.main import create_app
from app.models.asset import Asset
from app.models.matching import ProductAsset
from app.models.product import Product, Variant
from app.models.production import PrintStatistics

NP, NA = int(sys.argv[1]) if len(sys.argv) > 1 else 5000, int(sys.argv[2]) if len(sys.argv) > 2 else 50000
cfg = AppConfig(); cfg.database.path = tempfile.mkdtemp() + "/perf.db"
random.seed(1)
with TestClient(create_app(cfg)) as c:
    sf = c.app.state.session_factory
    t = time.time()
    with sf() as s:
        s.bulk_insert_mappings(Product, [dict(shopify_gid=f"gid://shopify/Product/{i}", title=f"Dragon figure {i}", handle=f"dragon-{i}", status="ACTIVE",
                                              description="", tags_json=["fantasy"], product_type="Figure", remote_state="present") for i in range(NP)])
        s.flush()
        s.bulk_insert_mappings(Variant, [dict(product_id=i + 1, shopify_gid=f"gid://shopify/ProductVariant/{i}", sku=f"SKU{i}", title="Default", position=1,
                                              remote_state="present") for i in range(NP)])
        s.bulk_insert_mappings(Asset, [dict(filename=f"model_{i}.stl", extension="stl", category="mesh", physical_path=f"/lib/{i % 500}/model_{i}.stl",
                                            virtual_path=f"/lib/{i % 500}/model_{i}.stl", source_type="file", file_size=1000 + i,
                                            sha256=hashlib.sha256(str(i % (NA - 100)).encode()).hexdigest(), availability_status="available",
                                            metadata_json={}) for i in range(NA)])
        s.flush()
        s.bulk_insert_mappings(ProductAsset, [dict(product_id=i + 1, asset_id=i + 1, status="suggested", is_confirmed=False, match_method="score",
                                                   relationship_type="primary_model", score=50) for i in range(min(NP, NA))])
        s.commit()
    print(f"seeded {NP} products, {NA} assets in {time.time() - t:.1f}s")
    for path in ("/api/health", "/api/assets/stats", "/api/products/stats", "/api/assets?page_size=50", "/api/assets?q=model_77&page_size=50",
                 "/api/assets/duplicates", "/api/products?page_size=50", "/api/products?q=dragon&page_size=50", "/api/matching/stats",
                 "/api/analytics/overview", "/api/jobs?limit=50", "/api/production/analytics"):
        t = time.time(); r = c.get(path); dt = time.time() - t
        print(f"{dt * 1000:8.0f} ms  {r.status_code}  {path}")
    t = time.time(); r = c.post("/api/matching/suggest", json={}); print(f"{(time.time() - t) * 1000:8.0f} ms  {r.status_code}  POST /api/matching/suggest  {str(r.json())[:120]}")
