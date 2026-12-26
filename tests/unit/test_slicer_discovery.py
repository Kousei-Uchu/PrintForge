"""Slicer preset discovery (0.43.0): user presets are resolved through `inherits`, registered as full files, and machine presets make printers."""
import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.core.database import Base
from app.models.production import Printer
from app.models.slicing import SlicerProfile
from app.services.slicing import discover


class _Cfg:                    # only what discover touches: a data folder and no detectable slicer
    def __init__(self, d: Path):
        self.data_dir = d

        class _S:
            class orcaslicer: executable = None; enabled = True
            class bambu_studio: executable = None; enabled = True
        self.slicers = _S


@pytest.fixture()
def session():
    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng)
    with sessionmaker(eng)() as s:
        yield s


def _w(p: Path, d: dict):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d))


def _tree(tmp_path: Path) -> Path:
    root = tmp_path / "OrcaSlicer"
    _w(root / "system/Vendor/machine/Base Printer.json", {"name": "Base Printer", "printable_area": ["0x0", "256x0", "256x256", "0x256"], "printable_height": "250",
                                                         "nozzle_diameter": ["0.4"], "printer_model": "X1", "retraction_length": "0.8"})
    _w(root / "system/Vendor/process/Base Process.json", {"name": "Base Process", "layer_height": "0.2", "sparse_infill_density": "15%", "wall_loops": "2"})
    _w(root / "user/default/machine/My Printer.json", {"name": "My Printer", "inherits": "Base Printer", "nozzle_diameter": ["0.6"]})
    _w(root / "user/default/process/My Process.json", {"name": "My Process", "inherits": "Base Process", "layer_height": "0.28"})
    _w(root / "user/default/process/Orphan.json", {"name": "Orphan", "inherits": "Nothing Like It", "layer_height": "0.1"})
    return root


def test_scan_lists_user_presets(tmp_path):
    root = _tree(tmp_path)
    r = discover.scan("orcaslicer", None, roots=[root])
    assert {(i["kind"], i["name"]) for i in r["items"]} == {("machine", "My Printer"), ("process", "My Process"), ("process", "Orphan")}
    assert r["system_presets_known"]["machine"] == 1


def test_resolve_child_wins_and_is_full(tmp_path):
    root = _tree(tmp_path)
    idx = discover.SystemIndex([root / "system"])
    full, notes = discover.resolve_full(root / "user/default/process/My Process.json", "process", idx)
    assert full["layer_height"] == "0.28" and full["wall_loops"] == "2" and full["inherits"] == "" and not notes


def test_import_registers_full_files_makes_printer_and_reports_orphan(tmp_path, session):
    root = _tree(tmp_path)
    cfg = _Cfg(tmp_path / "data")
    out = discover.import_presets(session, cfg, "orcaslicer", None, roots=[root])
    session.commit()
    assert {a["name"] for a in out["added"]} == {"My Printer", "My Process"}
    assert [x["name"] for x in out["skipped"]] == ["Orphan"] and "Nothing Like It" in out["skipped"][0]["reason"]
    prof = session.scalar(select(SlicerProfile).where(SlicerProfile.name == "My Process"))
    assert json.loads(Path(prof.path).read_text())["wall_loops"] == "2"
    pr = session.scalar(select(Printer))
    assert (pr.name, pr.build_volume_x, pr.build_volume_y, pr.build_volume_z, pr.nozzle_diameter_mm) == ("My Printer", 256.0, 256.0, 250.0, 0.6)
    assert pr.slicer_profile_id is not None


def test_import_twice_is_idempotent(tmp_path, session):
    root = _tree(tmp_path)
    cfg = _Cfg(tmp_path / "data")
    discover.import_presets(session, cfg, "orcaslicer", None, roots=[root]); session.commit()
    again = discover.import_presets(session, cfg, "orcaslicer", None, roots=[root]); session.commit()
    assert again["added"] == [] and again["refreshed"] == [] and again["printers_created"] == []
    assert len(session.scalars(select(SlicerProfile)).all()) == 2 and len(session.scalars(select(Printer)).all()) == 1
