"""Combining project files, and noticing that the slicer saved the result. Made-up 3MFs; no slicer is run."""
import json
import os
import zipfile
from pathlib import Path

from app.services.assisted import merge, save_watch

NS = 'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"'


def _project(path: Path, colour: str) -> Path:
    tri = '<mesh><vertices><vertex x="0" y="0" z="0"/><vertex x="1" y="0" z="0"/><vertex x="0" y="1" z="0"/></vertices>' \
          '<triangles><triangle v1="0" v2="1" v3="2" paint_color="4"/></triangles></mesh>'
    model = f'<model {NS}><resources><object id="1" type="model">{tri}</object></resources>' \
            '<build><item objectid="1" transform="1 0 0 0 1 0 0 0 1 128 128 0"/></build></model>'
    config = '<config><object id="1"><metadata key="extruder" value="1"/></object><plate><metadata key="plater_id" value="1"/>' \
             '<model_instance><metadata key="object_id" value="1"/><metadata key="instance_id" value="0"/></model_instance></plate></config>'
    settings = {"printable_area": ["0x0", "256x0", "256x256", "0x256"], "filament_colour": [colour], "filament_type": ["PLA"]}
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(merge.MODEL, model)
        z.writestr(merge.CONFIG, config)
        z.writestr(merge.PROJECT, json.dumps(settings))
    return path


def test_merge_adds_plates_and_new_filaments(tmp_path):
    out = tmp_path / "out.3mf"
    info = merge.merge([_project(tmp_path / "a.3mf", "#FF0000"), _project(tmp_path / "b.3mf", "#0000FF")], out)
    assert (info["plates"], info["objects"], info["filaments"]) == (2, 2, 2)
    with zipfile.ZipFile(out) as z:
        model = z.read(merge.MODEL).decode()
        assert json.loads(z.read(merge.PROJECT))["filament_colour"] == ["#FF0000", "#0000FF"]
    assert 'paint_color="4"' in model and 'paint_color="8"' in model          # the second file's paint follows its filament
    assert "435.2 128 0" in model                                             # and its object sits on the second plate


def test_paint_codes_renumber_including_high_filaments():
    assert merge.remap_paint("4", {1: 2}) == "8"
    assert merge.remap_paint("8", {2: 3}) == "0C"
    assert merge.remap_paint("0C", {3: 1}) == "4"
    assert merge.remap_paint("8441", {1: 2}).endswith("1")                    # a split triangle keeps its shape


def test_save_is_seen_only_after_the_file_settles(tmp_path):
    p = _project(tmp_path / "p.3mf", "#FF0000")
    assert save_watch.state(p) == "none"
    save_watch.start(p)
    assert save_watch.state(p, now=0) == "waiting"
    _project(p, "#00FF00")
    os.utime(p, ns=(1, 1))
    assert save_watch.state(p, now=10) == "saving"
    assert save_watch.state(p, now=11) == "saving"
    assert save_watch.state(p, now=14) == "saved"
    p.write_bytes(b"half written")
    assert save_watch.state(p, now=20) == "saving"
    assert save_watch.state(p, now=30) == "saving"
