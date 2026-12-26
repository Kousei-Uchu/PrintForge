"""Ball-and-socket connections (D74): connect_joints solves on a synthetic 3MF, the routes store and list them, and the scene spec places the pieces.
Run: python -m pytest tests/unit/test_connections.py -q"""
from __future__ import annotations

import sys
import tempfile
import zipfile
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

trimesh = pytest.importorskip("trimesh")
pytest.importorskip("manifold3d")
from fastapi.testclient import TestClient  # noqa: E402

from app.core.config import AppConfig  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models.asset import Asset  # noqa: E402
from app.models.product import Product  # noqa: E402
from app.models.product_model import ProductModel  # noqa: E402


def _obj_xml(i: int, m) -> str:
    v = "".join(f'<vertex x="{x:.5f}" y="{y:.5f}" z="{z:.5f}"/>' for x, y, z in m.vertices)
    t = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in m.faces)
    return f'<object id="{i}" type="model"><mesh><vertices>{v}</vertices><triangles>{t}</triangles></mesh></object>'


def make_ball_and_socket_3mf(path: Path, body_transform: str = "1 0 0 0 1 0 0 0 1 0 0 0") -> None:
    """Object 1: a base with a neck and a ball (radius 4). Object 2: a block with a spherical cavity (radius 4.3), turned 90 degrees and set 60 mm away."""
    base = trimesh.creation.box([24, 24, 8]); base.apply_translation([0, 0, 4])
    neck = trimesh.creation.cylinder(radius=2.0, height=6); neck.apply_translation([0, 0, 11])
    ball = trimesh.creation.icosphere(subdivisions=4, radius=4.0); ball.apply_translation([0, 0, 17])
    body = trimesh.boolean.union([base, neck, ball], engine="manifold")
    blk = trimesh.creation.box([24, 24, 14]); blk.apply_translation([0, 0, 7])
    cav = trimesh.creation.icosphere(subdivisions=4, radius=4.3); cav.apply_translation([0, 0, 7])
    sock = trimesh.boolean.difference([blk, cav], engine="manifold")
    model = ('<?xml version="1.0" encoding="UTF-8"?><model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"><resources>'
             + _obj_xml(1, body) + _obj_xml(2, sock) + "</resources><build>"
             + f'<item objectid="1" transform="{body_transform}"/>'
             + '<item objectid="2" transform="1 0 0 0 0 1 0 -1 0 60 0 14"/></build></model>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/></Types>')
        z.writestr("_rels/.rels", '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
        z.writestr("3D/3dmodel.model", model)


def test_connect_joints_signature_and_result():
    from app.services.assisted import connect_joints as cj
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "j.3mf"
        make_ball_and_socket_3mf(f)
        r = cj.connect_joints(str(f), body_ids=["1"], appendage_ids=["2"], return_result=True)
    assert r["body"] == "1" and r["appendage"]["id"] == "2" and r["plate"] == 1
    assert np.allclose(r["joint"]["pivot"], [0, 0, 17], atol=0.3)          # the ball centre, in the body's own frame
    M = np.array(r["world_transform"])
    assert M.shape == (4, 4) and set(r["poses_before"]) == {"1", "2"}
    # applying the move to the socket's old pose puts the cavity centre on the ball centre
    P2 = np.array(r["poses_before"]["2"])
    cavity_before = (P2 @ np.array([0, 0, 7, 1.0]))[:3]
    assert np.allclose((M @ np.append(cavity_before, 1.0))[:3], [0, 0, 17], atol=0.3)


@pytest.fixture()
def client_and_ids(tmp_path):
    lib = tmp_path / "lib"; lib.mkdir()
    f = lib / "Busy_Bobcat_SKU123.3mf"
    make_ball_and_socket_3mf(f)
    cfg = AppConfig.model_validate({"database": {"path": str(tmp_path / "f.db")}, "filesystem": {"scan_roots": [str(lib)]}})
    with TestClient(create_app(cfg, start_workers=False)) as c:
        aid = c.post("/api/assets/locate", json={"path": str(f)}).json()["asset"]["id"]
        sf = c.app.state.session_factory
        with sf() as s:
            p = Product(shopify_gid="gid://shopify/Product/1", title="Bobcat", remote_state="present")
            s.add(p); s.flush()
            a = s.get(Asset, aid)
            s.add(ProductModel(product_id=p.id, asset_id=aid, asset_sha256=a.sha256, objects_json=[{"object_id": 1, "quantity": 1}, {"object_id": 2, "quantity": 1}]))
            s.commit()
            pid = p.id
        yield c, pid, aid


def test_solve_save_list_delete(client_and_ids):
    c, pid, _ = client_and_ids
    r = c.post(f"/api/products/{pid}/connections/solve", json={"body_ids": ["1"], "appendage_ids": ["2"]}).json()
    assert r["found"] and r["result"]["whole_objects_only"] and len(r["result"]["viewer_matrix"]) == 12
    assert "saved" not in r and c.get(f"/api/products/{pid}/connections").json()["items"] == []     # solving alone saves nothing
    r = c.post(f"/api/products/{pid}/connections/solve", json={"body_ids": ["1"], "appendage_ids": ["2"], "save": True, "name": "Head"}).json()
    cid = r["saved"]["id"]
    items = c.get(f"/api/products/{pid}/connections").json()["items"]
    assert [i["name"] for i in items] == ["Head"] and not items[0]["stale"]
    assert c.delete(f"/api/connections/{cid}").json() == {"ok": True}
    assert c.get(f"/api/products/{pid}/connections").json()["items"] == []


def test_solve_errors_are_plain(client_and_ids):
    c, pid, _ = client_and_ids
    assert c.post(f"/api/products/{pid}/connections/solve", json={"body_ids": ["1"], "appendage_ids": ["1"]}).status_code in (400, 409, 422)
    bad = c.post(f"/api/products/{pid}/connections/solve", json={"body_ids": ["1"], "appendage_ids": ["99"]})
    assert bad.status_code in (400, 409, 422)
    assert c.post("/api/products/9999/connections/solve", json={"body_ids": ["1"], "appendage_ids": ["2"]}).status_code == 404


def test_file_first_suggestions_and_locate(client_and_ids):
    c, pid, aid = client_and_ids
    items = c.get(f"/api/assisted/assets/{aid}/product-suggestions").json()["items"]
    assert isinstance(items, list)
    assert c.post("/api/assets/locate", json={"sha256": c.get(f"/api/assets/{aid}").json()["sha256"]}).json()["found"] is True


def test_scene_spec_places_the_socket_on_the_ball(tmp_path):
    """Even with the body turned and moved on the plate, the saved connection puts the socket's cavity on the ball in the render scene,
    and the pivot sits at the ball (D74). The slicing plate is untouched: the file itself is not changed."""
    from app.services.render import scene_spec
    lib = tmp_path / "lib"; lib.mkdir()
    f = lib / "Turned.3mf"
    make_ball_and_socket_3mf(f, body_transform="0 0 -1 0 1 0 1 0 0 -30 12 5")          # body turned 90 degrees about Y and moved
    before = f.read_bytes()
    cfg = AppConfig.model_validate({"database": {"path": str(tmp_path / "f.db")}, "filesystem": {"scan_roots": [str(lib)]}})
    with TestClient(create_app(cfg, start_workers=False)) as c:
        aid = c.post("/api/assets/locate", json={"path": str(f)}).json()["asset"]["id"]
        sf = c.app.state.session_factory
        with sf() as s:
            p = Product(shopify_gid="gid://shopify/Product/2", title="Turned", remote_state="present")
            s.add(p); s.flush()
            s.add(ProductModel(product_id=p.id, asset_id=aid, asset_sha256=s.get(Asset, aid).sha256,
                               objects_json=[{"object_id": 1, "quantity": 1}, {"object_id": 2, "quantity": 1}]))
            s.commit(); pid = p.id
        assert c.post(f"/api/products/{pid}/connections/solve", json={"body_ids": ["1"], "appendage_ids": ["2"], "save": True}).json()["found"]
        reg = c.app.state.registry
        with sf() as s:
            spec, arrays = scene_spec.build_spec(s, cfg, reg, pid)
    assert f.read_bytes() == before
    objs = {o["object_id"]: o for o in spec["objects"]}
    sock, body = objs[2], objs[1]
    assert sock.get("matrix") and sock["connected_to"] == 1 and not body.get("matrix")
    (cn,) = spec["connections"]
    pivot = np.array(cn["pivot"])
    assert np.allclose(pivot, np.array(body["offset"]) + [0, 0, 17], atol=0.3)         # the ball, in the body's own space plus its place in the row
    M = np.array(sock["matrix"]).reshape(4, 4)
    verts = np.concatenate([arrays[p["mesh_key"] + "_v"] for p in sock["parts"]])
    # the cavity is a hole in the middle of a 24 x 24 x 14 block: the block's centre (12 mm from the base face) maps to the ball when the block's bottom is at the cavity
    lo, hi = verts.min(axis=0), verts.max(axis=0)
    centre = (lo + hi) / 2
    assert np.allclose((M @ np.append(centre, 1.0))[:3], pivot, atol=0.5)


def test_twist_is_a_turn_about_the_neck_axis_through_the_ball_centre():
    """The twist used by connect_joints (D89) is spin_about_axis: it keeps the ball centre fixed and turns by the angle given."""
    from app.services.assisted import connect_joints as cj
    c, n = np.array([3.0, 4.0, 5.0]), np.array([0.0, 1.0, 0.0])
    S = cj.spin_about_axis(c, n, np.radians(90))
    assert np.allclose((S @ np.append(c, 1.0))[:3], c)
    assert np.allclose(S[:3, :3] @ [1, 0, 0], [0, 0, -1], atol=1e-9)


def test_limb_target_hangs_legs_down_and_points_heads_away():
    """D91: a joint low on the body means a leg, which hangs along the body's down; a joint high on it means a head or tail, which points away from the middle."""
    import trimesh
    from app.services.assisted import connect_joints as cj
    body = trimesh.creation.box(extents=(60, 30, 20))            # a long body, centred on the origin, +Z up
    up = np.array([0.0, 0.0, 1.0])
    low, why = cj.limb_target(body, up, np.array([20.0, 15.0, -8.0]), "auto")         # a shoulder on the lower side
    assert np.allclose(low, [0, 0, -1]) and "down" in why
    high, _ = cj.limb_target(body, up, np.array([30.0, 0.0, 6.0]), "auto")            # a neck at the top front
    assert np.allclose(high, [30.0, 0.0, 6.0])
    assert np.allclose(cj.limb_target(body, up, np.array([20.0, 15.0, -8.0]), "outward")[0], [20.0, 15.0, -8.0])
    assert np.allclose(cj.limb_target(body, None, np.array([20.0, 15.0, -8.0]), "auto")[0], [20.0, 15.0, -8.0])   # no up known: the old behaviour
    # the spin that turns a leg lying forward (limb along +X) to hang down, about a neck axis along Y, is 90 degrees
    fixed = {"plane": {"n": np.array([0.0, 1.0, 0.0])}, "center": np.zeros(3)}
    S, deg = cj.facing_spin(np.eye(4), None, fixed, np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, -1.0]))
    assert abs(abs(deg) - 90) < 1e-6 and np.allclose(S[:3, :3] @ [1, 0, 0], [0, 0, -1], atol=1e-9)
