"""How much parallel hashing helps on this machine (python scripts/bench_scan.py [files] [megabytes_each]).
Writes made-up STL-sized files into a temporary folder, scans it with 1 and with N hashing workers, prints the times. The first run is
done with the workers so the second (one at a time) benefits from the system's file cache: the comparison favours the slow way, if anything."""
from __future__ import annotations

import os, sys, tempfile, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.core.config import AppConfig, DatabaseConfig, FilesystemConfig
from app.core.database import create_db_engine, make_session_factory, run_migrations
from app.services import resources
from app.services.asset_indexer.formats import FormatRegistry
from app.services.asset_indexer.scanner import ScanManager


def scan(root: Path, workers: int, db: Path) -> float:
    cfg = AppConfig(database=DatabaseConfig(path=str(db)), filesystem=FilesystemConfig(scan_drives=False))
    run_migrations(cfg.db_path)
    engine = create_db_engine(cfg.db_path)
    mgr = ScanManager(make_session_factory(engine), cfg.filesystem, FormatRegistry.from_yaml(), hash_workers=workers)
    t0 = time.perf_counter()
    mgr.start([root]); mgr.wait(3600)
    took = time.perf_counter() - t0
    engine.dispose()
    return took


def main(files: int = 120, mb: int = 8) -> None:
    cfg = AppConfig()
    n = resources.hash_workers(cfg)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "lib"
        blob = os.urandom(1024 * 1024)
        for d in range(max(1, files // 20)):
            folder = root / f"project {d}"; folder.mkdir(parents=True)
            for i in range(20):
                (folder / f"part{i}.stl").write_bytes(b"solid x\n" + blob * mb + os.urandom(64) + bytes([d, i]))
        total = files // 20 * 20
        t_par = scan(root, n, Path(tmp) / "a" / "f.db")
        t_one = scan(root, 1, Path(tmp) / "b" / "f.db")
        print(f"{total} files x {mb} MB; {resources.cpu_count()} cores; {n} hashing workers\n  {n} at once: {t_par:6.2f} s\n  1 at once:  {t_one:6.2f} s  ({t_one / t_par:.1f}x)")


if __name__ == "__main__":
    main(*(int(a) for a in sys.argv[1:3]))
