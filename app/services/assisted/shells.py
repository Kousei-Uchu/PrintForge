"""Split a mesh into its separate shells (connected pieces) (DECISIONS D54).

A print-in-place chain, a mail or a snake is usually ONE mesh in the file whose links are separate, unconnected shells. The joint and nesting
analyses compare parts, so a mesh like that has to be cut into shells first. Two triangles belong to one shell when they share a vertex
(after rounding to `tol` mm). Nothing here changes the owner's file.
"""
from __future__ import annotations

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components


def shell_labels(tris: np.ndarray, tol: float = 1e-4) -> np.ndarray:
    """Per-triangle shell number (0..n-1, in order of first appearance)."""
    t = np.asarray(tris, dtype=np.float64)
    if not len(t):
        return np.zeros(0, dtype=np.int64)
    v = np.round(t.reshape(-1, 3) / tol).astype(np.int64)
    _u, inv = np.unique(v, axis=0, return_inverse=True)
    inv = inv.reshape(-1, 3)
    n = int(inv.max()) + 1
    r, c = np.r_[inv[:, 0], inv[:, 1]], np.r_[inv[:, 1], inv[:, 2]]
    _k, lab = connected_components(coo_matrix((np.ones(len(r)), (r, c)), shape=(n, n)), directed=False)
    tl = lab[inv[:, 0]]
    _ids, first = np.unique(tl, return_index=True)
    order = np.argsort(first)                      # renumber by first appearance so results are stable
    remap = np.empty(len(order), dtype=np.int64)
    remap[_ids[order]] = np.arange(len(order))
    return remap[tl]


def split_shells(tris: np.ndarray, tol: float = 1e-4, min_triangles: int = 4) -> list[np.ndarray]:
    """The shells of `tris`, each an (n,3,3) array. Specks smaller than `min_triangles` are dropped."""
    lab = shell_labels(tris, tol)
    return [tris[lab == i] for i in range(int(lab.max()) + 1 if len(lab) else 0) if int((lab == i).sum()) >= min_triangles]
