"""Group files, folders and zips that are really one project, and pick the newest copy (DECISIONS D59).

Pure functions over plain rows, so they can be tested and timed without a database (8,000 assets group in well under a second).

How a project is found:
1. Every file gets a PROJECT NAME: the nearest folder above it (or the zip it is in, then the folders inside the zip) whose name is not generic
   ("STL", "files", "Downloads", "supported" ...) and is not one of the scan roots themselves. Names are compared after removing version and copy
   words (v2, final, (1), copy, old, dates), so `Dragon`, `Dragon v2`, `Dragon (1)` and `Dragon.zip` are one project. A file with no usable folder is
   grouped only with files of the same normalised name.
2. Projects that share files with identical content are joined (a renamed folder, a zip whose folder was renamed) when the shared files cover at least
   half of the smaller project; content shared by many projects (a calibration cube) is ignored.
3. Inside a project, copies of the same file are those with the same path under the project (zip, unzipped and extra copies line up) and the same
   normalised name (body.stl, body_v2.stl, body (1).stl). The most recently modified copy is the PRIMARY (ties: a loose file over a zip entry, then the
   bigger file); an identical copy is a DUPLICATE, a different older one is an OLDER_VERSION. Different files of the project are all primaries.
Nothing is moved or deleted; this only proposes.
"""
from __future__ import annotations

import itertools
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Iterable

GENERIC = {
    "stl", "stls", "3mf", "3mfs", "obj", "objs", "step", "file", "files", "model", "models", "part", "parts", "support", "supports", "supported", "unsupported",
    "presupported", "pre-supported", "presupport", "nosupport", "nosupports", "sliced", "gcode", "gcodes", "source", "sources", "src", "cad", "print", "prints", "printing",
    "3dprint", "3dprints", "3d print", "3d prints", "3d printing", "image", "images", "img", "pics", "pictures", "photos", "render", "renders", "doc", "docs", "documents",
    "extras", "extra", "bonus", "misc", "other", "old", "archive", "archives", "backup", "backups", "new", "final", "download", "downloads", "desktop", "temp", "tmp",
    "unzipped", "extracted", "export", "exports", "output", "lychee", "chitubox", "cults", "cults3d", "thingiverse", "printables", "makerworld", "myminifactory",
    "patreon", "stl files", "stlfiles", "models and files", "print files", "printfiles", "mesh", "meshes", "geometry", "plates", "plate", "slicer", "project", "projects",
    "shared", "mnt", "users", "home", "c:", "d:", "e:", "f:", "g:", "volumes",
}
_TOKEN = re.compile(r"(?<![a-z0-9])(?:v\d+(?:\.\d+)*|rev\d+|final\d*|new\d*|old\d*|fixed?\d*|updated?\d*|latest|copy(?: \d+)?|backup\d*|bak\d*|orig(?:inal)?\d*|test\d*|"
                    r"unzipped|extracted|repaired|remesh(?:ed)?)(?![a-z])")
_PAREN_NUM = re.compile(r"[\(\[]\s*\d+\s*[\)\]]")
_DATE = re.compile(r"(?<!\d)(?:\d{4}[-_.]\d{2}[-_.]\d{2}|\d{8})(?!\d)")


def norm_key(name: str) -> str:
    """Lower-case, version and copy words removed, only letters and digits kept: 'Dragon_v2 (1)' and 'dragon FINAL' both give 'dragon'."""
    s = re.sub(r"\.(zip|rar|7z|stl|3mf|obj|step|stp|gcode)$", "", (name or "").lower().strip())
    s = _PAREN_NUM.sub(" ", s)
    s = _DATE.sub(" ", s)
    s = _TOKEN.sub(" ", s.replace("_", " ").replace("-", " ").replace(".", " "))
    return re.sub(r"[^a-z0-9]+", "", s)


def is_generic(seg: str) -> bool:
    s = (seg or "").strip().lower()
    if not s or s in GENERIC or re.fullmatch(r"[\d\s._-]+", s) or re.fullmatch(r"\d+\s*(mm|cm|x\d+)?", s):
        return True
    return norm_key(s) in {re.sub(r"[^a-z0-9]+", "", g) for g in GENERIC}


@dataclass
class Row:
    id: int
    filename: str
    path: str                    # the real file on disk (the zip itself for an entry)
    internal: str | None = None  # path inside the zip for an entry
    sha: str | None = None
    modified: float | None = None
    size: int | None = None
    is_entry: bool = False
    kind: str = ""            # print role; a sliced project is never an older copy of its source model


def _split(p: str) -> list[str]:
    return [s for s in re.split(r"[\\/!]+", p or "") if s]


def _project_context(r: Row, roots: list[str]) -> tuple[list[str], str]:
    """(folder-ish segments from the top down, file name). For an entry the zip's name (without .zip) is one of the segments."""
    phys = _split(r.path)
    if r.is_entry:
        segs = phys[:-1] + [re.sub(r"\.(zip|rar|7z)$", "", phys[-1], flags=re.I)] + _split(r.internal or "")[:-1]
        fname = (_split(r.internal or "") or [r.filename])[-1]
    else:
        segs, fname = phys[:-1], (phys[-1] if phys else r.filename)
    for root in roots:                      # drop the scan root itself: its own name is not a project
        rs = [s.lower() for s in _split(root)]
        if rs and [s.lower() for s in phys[:len(rs)]] == rs:
            return ["\x00root"] + segs[len(rs):], fname
    return segs, fname


def project_of(r: Row, roots: list[str]) -> tuple[str, str, list[str], str]:
    """(key, display name, path under the project, file name)."""
    segs, fname = _project_context(r, roots)
    i = len(segs) - 1
    while i >= 0 and (segs[i] == "\x00root" or is_generic(segs[i])):
        i -= 1
    if i < 0 or segs[i] == "\x00root":
        return "file:" + norm_key(fname), fname.rsplit(".", 1)[0], [], fname
    return norm_key(segs[i]) or ("file:" + norm_key(fname)), segs[i], [s for s in segs[i + 1:]], fname


@dataclass
class Group:
    key: str
    name: str
    rows: list[tuple[Row, str, str]]      # (row, identity, role: primary | older_version | duplicate)
    primary_id: int | None


VARIANT_DIRS = {"supported", "unsupported", "presupported", "presupport", "nosupport", "nosupports", "support", "supports"}


def _identity(under: list[str], fname: str, kind: str = "") -> str:
    """The file's place within its project. Layout folders (STL, Files, Models ...) do not count, so a zip, an unzipped copy and a re-organised copy line up;
    folders that name a real variant (supported / unsupported) and any folder with a project-specific name do."""
    stem, _, ext = fname.rpartition(".")
    dirs = [norm_key(s) or s.lower() for s in under if (not is_generic(s)) or norm_key(s) in VARIANT_DIRS]
    return "|".join(dirs + [(norm_key(stem or fname) or (stem or fname).lower()) + "." + ext.lower() + ("#sliced" if kind == "sliced_project" else "")])


def _pick_primary(members: list[Row]) -> list[Row]:
    return sorted(members, key=lambda r: (-(r.modified or 0.0), 1 if r.is_entry else 0, -(r.size or 0), r.id))


def group_rows(rows: Iterable[Row], roots: list[str] | None = None, *, common_limit: int = 20, link_ratio: float = 0.5) -> list[Group]:
    roots = roots or []
    by_key: dict[str, list[tuple[Row, str, list[str], str]]] = defaultdict(list)
    for r in rows:
        key, name, under, fname = project_of(r, roots)
        by_key[key].append((r, name, under, fname))
    # join projects that share identical files
    parent = {k: k for k in by_key}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    sha_keys: dict[str, set[str]] = defaultdict(set)
    sha_count: dict[str, Counter] = {}
    for k, items in by_key.items():
        if k.startswith("file:"):
            continue
        shas = {r.sha for r, *_ in items if r.sha and (r.size or 0) >= 1024}
        sha_count[k] = shas
        for s in shas:
            sha_keys[s].add(k)
    pair: Counter = Counter()
    for s, ks in sha_keys.items():
        if 2 <= len(ks) <= common_limit:
            for a, b in itertools.combinations(sorted(ks), 2):
                pair[(a, b)] += 1
    for (a, b), n in pair.items():
        if n / max(1, min(len(sha_count[a]), len(sha_count[b]))) >= link_ratio:
            parent[find(a)] = find(b)
    merged: dict[str, list[tuple[Row, str, list[str], str]]] = defaultdict(list)
    for k, items in by_key.items():
        merged[find(k)].extend(items)
    out: list[Group] = []
    for root_key, items in merged.items():
        by_identity: dict[str, list[tuple[Row, str]]] = defaultdict(list)
        names: Counter = Counter()
        for r, name, under, fname in items:
            by_identity[_identity(under, fname, r.kind)].append((r, name))
            names[name] += 1
        members: list[tuple[Row, str, str]] = []
        primaries: list[Row] = []
        for ident, group in by_identity.items():
            ordered = _pick_primary([g[0] for g in group])
            top = ordered[0]
            primaries.append(top)
            members.append((top, ident, "primary"))
            for o in ordered[1:]:
                same = bool(o.sha and top.sha and o.sha == top.sha)
                members.append((o, ident, "duplicate" if same else "older_version"))
        newest = _pick_primary(primaries)[0] if primaries else None
        name = next((nm for r, nm, *_ in items if newest and r.id == newest.id), None) or names.most_common(1)[0][0]
        out.append(Group(key=root_key, name=name, rows=members, primary_id=newest.id if newest else None))
    out.sort(key=lambda g: (g.name.lower(), g.key))
    return out
