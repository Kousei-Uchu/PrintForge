"""Frame maths for the posing skeleton (D92), plain Python so it can be tested without Blender.

A pivot's frame is three unit vectors (x, y, z), the columns of its rotation. The bone built on a pivot has the same frame, with its long axis along y,
so y is where the bone points. These pick y to run along the limb (from the pivot to the middle of the piece it turns) instead of whatever the
joint's axis happened to leave, which made bones point the same way (world +Y) or at right angles to the limb they belong to."""
import math


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _unit(a):
    n = math.sqrt(_dot(a, a))
    return None if n < 1e-9 else (a[0] / n, a[1] / n, a[2] / n)


def _perp(a):
    """Some unit vector at right angles to the unit vector a."""
    helper = (1.0, 0.0, 0.0) if abs(a[0]) < 0.9 else (0.0, 1.0, 0.0)
    return _unit(_cross(a, helper))


def limb_frame(axis, limb, keep="z"):
    """(x, y, z) for a pivot whose bone should lie along `limb`.

    keep='z': z stays exactly `axis` (a hinge: turning about z is the joint's one movement and its limits are written about z); y is the limb with its
    component along the axis taken out. Returns None when the limb runs along the axis (y would be undefined): the caller keeps its old frame.
    keep='y': y is the limb itself, z is `axis` made square to it (any square direction when they coincide): for a ball and socket, which turns freely
    about all three axes, so nothing depends on which way z points."""
    a, l = _unit(axis), _unit(limb)
    if a is None or l is None:
        return None
    if keep == "z":
        y = _unit(tuple(l[i] - _dot(l, a) * a[i] for i in range(3)))
        if y is None:
            return None
        return _cross(y, a), y, a
    z = _unit(tuple(a[i] - _dot(a, l) * l[i] for i in range(3))) or _perp(l)
    return _cross(l, z), l, z
