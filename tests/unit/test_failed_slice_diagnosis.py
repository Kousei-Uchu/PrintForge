"""0.45.1: a slicer that crashes after writing G-code is explained from the G-code header; Snapmaker Orca files choose Orca."""
from app.services.asset_indexer.metadata import classify_application
from app.services.slicing import cli


def test_gcode_header_filament_count(tmp_path):
    g = tmp_path / "plate_1.gcode"
    g.write_text("; HEADER\n; filament_colour = #00AE42\n; printer_model = \n")
    assert cli.gcode_filament_count(str(tmp_path)) == (1, None)
    g.write_text("; filament_colour = #fff;#000;#9FB8BC;#C4A37D\n; printer_model = Snapmaker U1\n")
    assert cli.gcode_filament_count(str(tmp_path)) == (4, "Snapmaker U1")


def test_no_gcode(tmp_path):
    assert cli.gcode_filament_count(str(tmp_path)) == (None, None)


def test_snapmaker_orca_is_orca():
    assert classify_application("Snapmaker_Orca-2.3.2")["origin_app"] == "orcaslicer"
    assert classify_application("BambuStudio-02.09.01.70")["origin_app"] == "bambu_studio"
