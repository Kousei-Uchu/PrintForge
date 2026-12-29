"""Paint in the render scene (D87), and that Forge's Blender-side scripts at least parse (D88, D89). Nothing here runs Blender."""
import py_compile
from pathlib import Path

from app.services.assisted import geometry

ROOT = Path(__file__).resolve().parents[2] / "app" / "services" / "render"


def test_paint_dominant_reads_whole_and_split_codes():
    assert geometry.paint_dominant("4") == 1 and geometry.paint_dominant("8") == 2 and geometry.paint_dominant("0C") == 3
    assert geometry.paint_dominant(None) == 0 and geometry.paint_dominant("") == 0 and geometry.paint_dominant("zz") == 0
    # a triangle split three ways: two parts filament 1, one part filament 2 (nibbles are read last character first: 2, 4, 4, 8)
    assert geometry.paint_dominant("8442") == 1
    assert geometry.paint_dominant("4882") == 2
    # a split with an unpainted child counts as unpainted where it covers most
    assert geometry.paint_dominant("4002") == 0


def test_blender_side_files_parse():
    for f in [*(ROOT / "blender_scripts").glob("*.py"), ROOT / "blender_addon" / "forge_bridge.py"]:
        py_compile.compile(str(f), doraise=True)
