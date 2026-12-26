"""Build a clean release zip (python scripts/package_release.py [version]).
Includes the application, migrations, scripts, docs and config.example.yaml. Excludes your config.yaml, .env (secrets), the
database, logs, exports, virtual environments, caches and tests. Run from the project root."""
import sys, zipfile, re
from pathlib import Path

root = Path(__file__).resolve().parent.parent
version = sys.argv[1] if len(sys.argv) > 1 else re.search(r'version\s*=\s*"([^"]+)"', (root / "pyproject.toml").read_text()).group(1)
EXCLUDE_DIRS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", "data", "tests", "node_modules", ".mypy_cache"}
EXCLUDE_FILES = {"config.yaml", ".env"}
EXCLUDE_SUFFIX = {".db", ".db-wal", ".db-shm", ".log", ".pyc", ".zip"}
out = root.parent / f"forge-{version}.zip"
n = 0
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root)
        if p.is_dir() or set(rel.parts) & EXCLUDE_DIRS or p.name in EXCLUDE_FILES or p.suffix in EXCLUDE_SUFFIX:
            continue
        z.write(p, Path("forge") / rel)
        n += 1
print(f"wrote {out} ({n} files)")
