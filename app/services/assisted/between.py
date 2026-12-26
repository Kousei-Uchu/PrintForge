"""Assembling and posing two SEPARATE objects joined by a ball and socket (D71). Pure numpy: no database, nothing modified.

Print-and-snap models lay the pieces apart on the plate, so the plate says nothing about how they fit. What is known: the ball's centre (in the ball
object's own units), the socket's centre (in the socket object's), and for each the direction of its open side: the ball's stem, the socket's mouth.
Everything here is done in PLATE (world) millimetres, which is what the viewer draws:

* assembled: the socket's object is moved so its socket centre sits on the ball centre. Two ways to orient it:
  - "printed": keep the orientation it has on the plate, move only (right when the file lays each piece out the way it is worn, as snap-on heads often are);
  - "aligned": also turn it the shortest way so the socket's mouth faces along the ball's stem (right when the piece is printed upside down or on its side).
  Which one is the default is decided from how far the two directions already disagree; the owner can switch.
* posed: the socket's object turns about the ball centre by three angles (degrees, X then Y then Z, in the PLATE's fixed axes, not either object's own).

Twist about the stem is not fixed by shapes alone (a ball is round), so "aligned" picks the smallest turn; the three angles can add any twist.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from . import kinematics

ALIGNED_ABOVE_DEG = 25.0         # the two open sides disagree by more than this in the plate -> default to "aligned"
MODES = ("printed", "aligned")


def _unit(v: Any) -> np.ndarray | None:
    a = np.asarray(v, float) if v is not None else None
    if a is None or a.shape != (3,):
        return None
    n = float(np.linalg.norm(a))
    return a / n if n > 1e-9 else None


def to_world(M: np.ndarray | None, p: Any) -> np.ndarray:
    p = np.asarray(p, float)
    if M is None:
        return p
    return M[:3, :3] @ p + M[:3, 3]


def dir_to_world(M: np.ndarray | None, d: Any) -> np.ndarray | None:
    d = _unit(d)
    if d is None or M is None:
        return d
    return _unit(M[:3, :3] @ d)


def world_data(M_ball: np.ndarray | None, M_sock: np.ndarray | None, ball_centre: Any, socket_centre: Any, ball_dir: Any, socket_dir: Any) -> dict[str, Any]:
    """What is stored with the joint: the centres and open directions in plate space, and how far apart the two directions are as printed."""
    cb, cs = to_world(M_ball, ball_centre), to_world(M_sock, socket_centre)
    da, db = dir_to_world(M_ball, ball_dir), dir_to_world(M_sock, socket_dir)
    mis = None
    if da is not None and db is not None:
        mis = math.degrees(math.acos(max(-1.0, min(1.0, float(da @ db)))))
    return {"ball": cb.round(4).tolist(), "socket": cs.round(4).tolist(), "ball_dir": None if da is None else da.round(5).tolist(),
            "socket_dir": None if db is None else db.round(5).tolist(), "misalign_deg": None if mis is None else round(mis, 1)}


def default_mode(world: dict[str, Any]) -> str:
    m = world.get("misalign_deg")
    return "aligned" if m is not None and m > ALIGNED_ABOVE_DEG else "printed"


def rotation_between(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Smallest rotation (3x3) taking unit vector a onto unit vector b."""
    c = float(a @ b)
    if c > 1 - 1e-9:
        return np.eye(3)
    if c < -1 + 1e-9:
        ax = np.cross(a, [1.0, 0, 0])
        if np.linalg.norm(ax) < 1e-6:
            ax = np.cross(a, [0, 1.0, 0])
        return kinematics.rotation_about_axis(ax, 180.0)
    v = np.cross(a, b)
    return kinematics.rotation_about_axis(v, math.degrees(math.atan2(float(np.linalg.norm(v)), c)))


def rest_matrix(world: dict[str, Any], mode: str) -> np.ndarray:
    """4x4 that takes the socket object's plate matrix to its assembled one (premultiply: assembled = rest @ plate matrix)."""
    if mode not in MODES:
        raise ValueError(f"assembly must be one of {', '.join(MODES)}")
    cb, cs = np.asarray(world["ball"], float), np.asarray(world["socket"], float)
    R = np.eye(3)
    if mode == "aligned":
        da, db = _unit(world.get("ball_dir")), _unit(world.get("socket_dir"))
        if da is not None and db is not None:
            R = rotation_between(db, da)
    M = np.eye(4)
    M[:3, :3] = R
    M[:3, 3] = cb - R @ cs
    return M


def pose_matrix(world: dict[str, Any], mode: str, angles: list[float] | None) -> np.ndarray:
    """4x4 for the socket object: assembled, then turned about the ball centre by `angles` [x, y, z] degrees."""
    rest = rest_matrix(world, mode)
    if not angles or not any(angles):
        return rest
    return kinematics.about_point(kinematics.rotation_euler_xyz(list(angles)), np.asarray(world["ball"], float)) @ rest
