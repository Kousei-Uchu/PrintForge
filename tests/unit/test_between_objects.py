"""Joints between separate objects (D71): shape matching, assembling and posing, storage and decisions. Run: python -m pytest tests/unit/test_between_objects.py -q
   (or python tests/unit/test_between_objects.py). Uses synthetic meshes, no 3MF file needed."""
from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.services.assisted import between, kinematics, mating  # noqa: E402


def sphere_patch(r: float, t0: float, t1: float, outward: bool, centre=(0.0, 0.0, 0.0), nt: int = 48, nf: int = 96) -> np.ndarray:
    """Triangles of a sphere between polar angles t0..t1 (0 = +z). Normals point away from the centre when `outward`, else toward it."""
    th, ph = np.linspace(t0, t1, nt + 1), np.linspace(0, 2 * np.pi, nf + 1)
    P = np.array([[[r * math.sin(a) * math.cos(b), r * math.sin(a) * math.sin(b), r * math.cos(a)] for b in ph] for a in th]) + np.asarray(centre)
    tris = []
    for i in range(nt):
        for k in range(nf):
            a, b, c, d = P[i, k], P[i, k + 1], P[i + 1, k + 1], P[i + 1, k]
            tris += [(a, d, c), (a, c, b)] if outward else [(a, c, d), (a, b, c)]
    t = np.array(tris, float)
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    mid = t.mean(axis=1) - np.asarray(centre)
    flip = (np.einsum("ij,ij->i", n, mid) < 0) == outward
    t[flip] = t[flip][:, [0, 2, 1], :]
    return t


def cylinder(r: float, z0: float, z1: float, n: int = 48) -> np.ndarray:
    ang = np.linspace(0, 2 * np.pi, n + 1)
    tris = []
    for k in range(n):
        a, b = ang[k], ang[k + 1]
        p = lambda t, z: (r * math.cos(t), r * math.sin(t), z)  # noqa: E731
        tris += [(p(a, z0), p(b, z0), p(b, z1)), (p(a, z0), p(b, z1), p(a, z1))]
    return np.array(tris, float)


def ball_object() -> np.ndarray:
    """A ball of radius 5 centred at the origin on a stem that goes down (-z) into a block."""
    cap = 0.45
    return np.concatenate([sphere_patch(5.0, 0.0, math.pi - cap, True), cylinder(2.0, -14.0, -4.4)])


def socket_object() -> np.ndarray:
    """A head: a cup of radius 5.3 centred at the origin, its mouth facing down (-z), inside an outer shell of radius 9 with the same opening."""
    cap = 0.9
    inner = sphere_patch(5.3, 0.0, math.pi - cap, False)
    outer = sphere_patch(9.0, 0.0, math.pi - cap, True)
    return np.concatenate([inner, outer])


def Rx(deg: float) -> np.ndarray:
    M = np.eye(4)
    M[:3, :3] = kinematics.rotation_about_axis(np.array([1.0, 0, 0]), deg)
    return M


def T(x: float, y: float, z: float) -> np.ndarray:
    M = np.eye(4)
    M[:3, 3] = (x, y, z)
    return M


def find():
    found = mating.ball_sockets({1: ball_object(), 2: socket_object()}, {1: 1.0, 2: 1.0})
    pair = [f for f in found if f["ball_object"] == 1 and f["socket_object"] == 2]
    assert pair, f"no ball-in-socket found: {found}"
    return pair[0]


def test_detects_pair_and_open_sides():
    f = find()
    assert abs(f["ball_radius_mm"] - 5.0) <= 0.3 and abs(f["socket_radius_mm"] - 5.25) <= 0.3
    assert np.linalg.norm(f["ball_centre"]) < 0.4 and np.linalg.norm(f["socket_centre"]) < 0.4
    assert f["ball_dir"][2] < -0.9          # stem goes down
    assert f["socket_dir"][2] < -0.9        # mouth faces down


def _check(M_head, expect_mode: str):
    f = find()
    M_ball = T(0, 0, 20)
    w = between.world_data(M_ball, M_head, f["ball_centre"], f["socket_centre"], f["ball_dir"], f["socket_dir"])
    assert between.default_mode(w) == expect_mode, w
    for mode in between.MODES:
        P = between.rest_matrix(w, mode)
        c = (P @ M_head)[:3, :3] @ np.asarray(f["socket_centre"]) + (P @ M_head)[:3, 3]
        assert np.allclose(c, w["ball"], atol=1e-6), (mode, c, w["ball"])
    P = between.rest_matrix(w, "aligned")
    mouth = (P @ M_head)[:3, :3] @ np.asarray(f["socket_dir"])
    assert np.allclose(mouth / np.linalg.norm(mouth), w["ball_dir"], atol=0.02)
    for ang in ([30, 0, 0], [0, -40, 25], [0, 0, 170]):                                # turning keeps the socket centre on the ball
        Q = between.pose_matrix(w, expect_mode, ang) @ M_head
        c = Q[:3, :3] @ np.asarray(f["socket_centre"]) + Q[:3, 3]
        assert np.allclose(c, w["ball"], atol=1e-6)
    return w


def test_printed_as_is():
    w = _check(T(40, 0, 0), "printed")
    assert w["misalign_deg"] < 5


def test_printed_upside_down_defaults_to_aligned():
    w = _check(T(40, 0, 0) @ Rx(180), "aligned")
    assert w["misalign_deg"] > 170


def test_turn_matches_kinematics():
    f = find()
    w = between.world_data(T(0, 0, 20), T(40, 0, 0), f["ball_centre"], f["socket_centre"], f["ball_dir"], f["socket_dir"])
    P0, P1 = between.pose_matrix(w, "printed", None), between.pose_matrix(w, "printed", [0, 0, 90])
    R = P1[:3, :3] @ P0[:3, :3].T
    assert np.allclose(R, kinematics.rotation_euler_xyz([0, 0, 90]), atol=1e-9)


def test_service_roundtrip():
    """Store, confirm, re-detect keeps the decision, pose and clamp, in a throwaway database."""
    import tempfile
    from datetime import datetime, timezone
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app.core.database import Base
    from app.models.asset import Asset
    from app.models.product import Product
    from app.models.product_model import ProductJoint, ProductModel
    from app.services.assisted import joint_service as js

    eng = create_engine(f"sqlite:///{tempfile.mkdtemp()}/t.db")
    Base.metadata.create_all(eng)
    f = find()
    f.update(ball_name="Body", socket_name="Head")
    first = {1: T(0, 0, 20), 2: T(40, 0, 0) @ Rx(180)}
    now = datetime.now(timezone.utc)
    with Session(eng) as s:
        p = Product(shopify_gid="gid://x/1", title="Dog", remote_state="present")
        s.add(p)
        s.flush()
        m = ProductModel(product_id=p.id, objects_json=[{"object_id": 1}, {"object_id": 2}])
        s.add(m)
        a = Asset.__new__(Asset)
        s.flush()
        class A:  # the asset is only read for its hash
            sha256 = "abc"
        n = js._store_between(s, m, A, [f], first, {1: ("Body",), 2: ("Head",)}, now)
        assert n == 1
        j = s.query(ProductJoint).one()
        assert j.object_id == 1 and j.object_b_id == 2 and j.status == "candidate" and j.assembly_json["mode"] == "aligned"
        listed = js.list_joints(s, p.id)
        assert len(listed["joints"]) == 1 and listed["joints"][0]["is_between"]
        for bad in ({"owner_kind": "revolute"}, {"assembly": "sideways"}):
            try:
                js.decide(s, j.id, **bad)
                raise AssertionError("should have been refused")
            except Exception as exc:        # InvalidOperationError
                assert "AssertionError" not in type(exc).__name__
        try:
            js.pose_between(s, p.id, j.id, angles=[0, 0, 10])
            raise AssertionError("an unconfirmed joint must not be posed")
        except Exception as exc:
            assert "confirm" in str(exc)
        js.decide(s, j.id, status="confirmed", limit_min_deg=-30, limit_max_deg=30, assembly="printed")
        again = js._store_between(s, m, A, [f], first, {1: ("Body",), 2: ("Head",)}, now)
        j = s.query(ProductJoint).one()
        assert again == 1 and j.status == "confirmed" and j.assembly_json["mode"] == "printed" and j.limit_max_deg == 30
        r = js.pose_between(s, p.id, j.id, angles=[0, 0, 80])
        assert r["angles_used"] == [0, 0, 30] and r["clamped"] and r["socket_object"] == 2 and len(r["matrix"]) == 12
        assert js.kinematic_summary(s, p.id)["between"][0]["joint_id"] == j.id
        assert js._confirmed_by_object(s, p.id)[1] == {}              # the in-object posing never sees it
        js._store_between(s, m, A, [], first, {}, now)               # found nothing this time: a decided joint stays
        assert s.query(ProductJoint).count() == 1


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
