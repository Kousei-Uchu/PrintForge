"""0.45.0: the slicing plate carries the 3MF's own project_settings.config, so the slicer uses the file's print settings when no profile is chosen."""
import io
import json
import zipfile

import numpy as np

from app.services.assisted import geometry, plate
from app.services.assisted.slicing import _file_settings


def _zip(files: dict[str, bytes]) -> zipfile.ZipFile:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for k, v in files.items():
            z.writestr(k, v)
    return zipfile.ZipFile(io.BytesIO(b.getvalue()))


def _plate(settings):
    tri = np.array([[[0, 0, 0], [10, 0, 0], [0, 10, 0]], [[0, 0, 0], [0, 10, 0], [0, 0, 10]]], dtype=float)
    it = plate.make_item(1, "Cube", 1, tri, None, 1)
    lay = plate.layout([it], (256.0, 256.0), 250.0)
    return plate.write_3mf([it], lay, "t", settings)


def test_raw_settings_read_back_exactly():
    raw = json.dumps({"layer_height": "0.12", "print_settings_id": "0.12mm Fine"}).encode()
    assert geometry.read_project_settings_raw(_zip({"Metadata/project_settings.config": raw})) == raw
    assert geometry.read_project_settings_raw(_zip({"Metadata/project_settings.config": b"not json"})) is None
    assert geometry.read_project_settings_raw(_zip({"3D/3dmodel.model": b"<model/>"})) is None


def test_plate_contains_file_settings_only_when_given():
    raw = json.dumps({"layer_height": "0.12"}).encode()
    with zipfile.ZipFile(io.BytesIO(_plate(raw))) as z:
        assert z.read("Metadata/project_settings.config") == raw
    with zipfile.ZipFile(io.BytesIO(_plate(None))) as z:
        assert "Metadata/project_settings.config" not in z.namelist()


class _It:
    def __init__(self, e):
        self.extruder = e


def test_file_settings_used_unless_plate_has_more_slots_than_file_filaments():
    info = {"project_settings_raw": b"{}", "project": {"filaments": [{}, {}], "printer_settings_id": "X1C", "process": "0.20mm", "layer_height": 0.2}}
    ok = _file_settings(info, [_It(1), _It(2)])
    assert ok["used"] and ok["raw"] == b"{}" and ok["printer"] == "X1C" and ok["skipped_reason"] is None
    bad = _file_settings(info, [_It(1), _It(3)])
    assert not bad["used"] and bad["raw"] is None and "3 colour slots" in bad["skipped_reason"]
    none = _file_settings({}, [_It(1)])
    assert not none["present"] and not none["used"] and none["skipped_reason"] is None
