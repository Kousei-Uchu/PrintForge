"""Timing check on a made-up library of about 8,000 assets (python scripts/bench_scale.py). Uses a temporary database; touches nothing of yours.
Prints the time of the calls the pages make most, so a change can be compared before and after (DECISIONS D61)."""
from __future__ import annotations

import random, statistics, sys, tempfile, time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from fastapi.testclient import TestClient
from sqlalchemy import insert

from app.core.config import AIConfig, AppConfig, DatabaseConfig, FilesystemConfig
from app.main import create_app
from app.models.asset import Asset
from app.services.asset_indexer.formats import FormatRegistry

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
CALLS = [
    ("assets: first page (sources)", "/api/assets?view=sources&page_size=50"),
    ("assets: sorted by size", "/api/assets?view=sources&sort=file_size&order=desc&page_size=50"),
    ("assets: search 'part3'", "/api/assets?view=sources&q=part3&page_size=50"),
    ("assets: page 60", "/api/assets?view=sources&page=60&page_size=50"),
    ("assets: duplicates only", "/api/assets?duplicates_only=true&page_size=50"),
    ("assets: weeded out", "/api/assets?view=other&page_size=50"),
    ("assets: stats", "/api/assets/stats"),
    ("assets: duplicate groups", "/api/assets/duplicates?limit=50"),
    ("library: summary", "/api/library/summary"),
    ("library: groups", "/api/library/groups?min_files=2&page_size=40"),
    ("products: stats", "/api/products/stats"),
    ("health", "/api/health"),
]


def seed(api: TestClient, projects: int) -> int:
    rnd = random.Random(3)
    rows = []
    for p in range(projects):
        for f in range(6):
            sha = f"{p:05d}{f}{rnd.randint(0, 2)}".ljust(64, "0")
            rows.append(dict(filename=f"part{f}.stl", extension=".stl", category="mesh", physical_path=f"/lib/Project {p}/STL/part{f}.stl",
                             virtual_path=f"/lib/Project {p}/STL/part{f}.stl", source_type="file", file_size=5000 + f * 37 + p, sha256=sha,
                             availability_status="available", scan_status="indexed", modified_at=T0 + timedelta(hours=rnd.randint(0, 5000)), hidden=False))
            if rnd.random() < 0.15:
                rows.append(dict(filename=f"part{f}.stl", extension=".stl", category="mesh", physical_path=f"/lib/Zips/Project {p}.zip", internal_path=f"Project {p}/STL/part{f}.stl",
                                 virtual_path=f"/lib/Zips/Project {p}.zip!/Project {p}/STL/part{f}.stl", source_type="archive_entry", file_size=5000 + f, sha256=sha,
                                 availability_status="available", scan_status="indexed", modified_at=T0 + timedelta(hours=rnd.randint(0, 5000)), hidden=False))
        rows.append(dict(filename="print.gcode", extension=".gcode", category="print", physical_path=f"/lib/Project {p}/print.gcode", virtual_path=f"/lib/Project {p}/print.gcode",
                         source_type="file", file_size=900, sha256=f"g{p:05d}".ljust(64, "0"), availability_status="missing", scan_status="indexed", modified_at=T0, hidden=False))
    with api.app.state.session_factory() as s:
        s.execute(insert(Asset), rows)
        s.commit()
    return len(rows)


def main(projects: int = 1100, repeats: int = 5) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cfg = AppConfig(database=DatabaseConfig(path=str(Path(tmp) / "forge.db")), ai=AIConfig(base_url="http://127.0.0.1:9"),
                        filesystem=FilesystemConfig(scan_drives=False, scan_roots=["/lib"]))
        with TestClient(create_app(cfg, FormatRegistry.from_yaml())) as api:
            n = seed(api, projects)
            api.post("/api/library/analyse", json={})
            api.app.state.library_analyser.wait(300)
            print(f"{n} assets seeded and analysed\n{'call':36} {'first':>8} {'median':>8} {'worst':>8}  (ms)")
            for label, url in CALLS:
                times = []
                for _ in range(repeats):
                    t0 = time.perf_counter(); r = api.get(url); times.append((time.perf_counter() - t0) * 1000)
                    assert r.status_code == 200, (url, r.status_code, r.text[:200])
                print(f"{label:36} {times[0]:8.0f} {statistics.median(times):8.0f} {max(times):8.0f}")


if __name__ == "__main__":
    main()
