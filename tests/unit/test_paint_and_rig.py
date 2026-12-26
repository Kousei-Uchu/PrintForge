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


def test_limb_frames_point_bones_along_limbs():
    """D92: a pivot's bone is its y axis. Hinge: z stays the axis, y is the limb square to it. Ball: y is the limb itself."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("rigmath", ROOT / "blender_scripts" / "rigmath.py")
    rm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rm)
    dot = lambda a, b: sum(p * q for p, q in zip(a, b))
    def check(x, y, z):                                           # unit, square to each other, right-handed
        assert all(abs(dot(v, v) - 1) < 1e-9 for v in (x, y, z)) and abs(dot(x, y)) < 1e-9 and abs(dot(y, z)) < 1e-9 and abs(dot(x, z)) < 1e-9
        c = rm._cross(x, y)
        assert all(abs(c[i] - z[i]) < 1e-9 for i in range(3))
    x, y, z = rm.limb_frame((0, 1, 0), (10, 5, -30), "z")         # a hinge about Y, a leg hanging down and a little out
    check(x, y, z)
    assert z == (0, 1, 0) and abs(y[0]) < 0.34 and y[2] < -0.9 and abs(y[1]) < 1e-9
    assert rm.limb_frame((0, 1, 0), (0, 40, 0), "z") is None       # limb along the axis: keep the old frame
    x, y, z = rm.limb_frame((0, 1, 0), (0, 3, -40), "y")           # a ball whose stem runs along the leg
    check(x, y, z)
    assert abs(y[1] - 3 / (9 + 1600) ** 0.5) < 1e-9
    x, y, z = rm.limb_frame((0, 0, 1), (0, 0, -40), "y")           # stem exactly along the limb: any square z will do
    check(x, y, z)
    assert rm.limb_frame((0, 0, 0), (1, 0, 0), "y") is None
