"""Deterministic, explainable product<->asset scoring (spec 8.3).

Every point awarded is recorded as a Signal with a human-readable detail, so a reviewer can see exactly
why a candidate was suggested. Scores are capped at 100. The weights are configuration defaults, not
calibrated probabilities. The visual signals (image_caption, ai_semantic) and the weight signal only score when evidence
exists (see Evidence); without it they contribute 0 and say so. They never auto-confirm a match (DECISIONS D28).
"""
from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Any

from app.core.config import MatchingConfig

_SPLIT = re.compile(r"[^a-z0-9]+")
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_ALNUM = re.compile(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])")
_ARCHIVE_SUFFIX = re.compile(r"(\.(zip|tar|gz|bz2|xz|tgz|tbz2|txz|7z|rar))+$", re.IGNORECASE)

# Words that say nothing about *which* product a file is.
NOISE_TOKENS = frozenset("""
stl obj 3mf step stp gcode amf final fixed fix repaired support supports supported unsupported presupported pre
print prints printable printing model models file files copy new old ver version mesh part parts scaled mm cm
the an of and for with by to in on 3d zip rar download downloads free default
documents desktop users user home stls misc backup archive program data tmp temp onedrive dropbox google drive
projects project forge library products source
""".split())

DECAY = (1.0, 0.9, 0.8)  # closer folders count slightly more

# Words a vision caption uses for almost anything; they carry no information about *which* object it is.
GENERIC_CAPTION = frozenset("""
figurine figure statue sculpture object item toy decorative decoration piece shape design model print printed render
clay grey gray blue small large simple detailed standing sitting base stand display ornament miniature a an the of on with
and in for from this that is are shown looks like type kind
""".split())

_UNIT_TO_CM3_PER_UNIT3 = {"millimeter": 1e-3, "centimeter": 1.0, "meter": 1e6, "inch": 16.387064, "foot": 28316.846592, "micron": 1e-12}
_GRAMS_PER = {"GRAMS": 1.0, "KILOGRAMS": 1000.0, "OUNCES": 28.349523125, "POUNDS": 453.59237}


def caption_tokens(texts: list[str | None] | list[str], ignore: frozenset[str] | set[str]) -> set[str]:
    """Significant, lightly-singularised tokens from vision-model captions/keywords (untrusted text: only tokenised)."""
    out: set[str] = set()
    for text in texts:
        for t in significant(tokens(text), ignore | GENERIC_CAPTION):
            if len(t) > 3 and t.endswith("s") and not t.endswith("ss"):
                t = t[:-1]
            out.add(t)
    return out


def grams_from_shopify(value: Any, unit: str | None) -> float | None:
    try:
        g = float(value) * _GRAMS_PER[unit or ""]
    except (KeyError, TypeError, ValueError):
        return None
    return g if g > 0 else None


def volume_cm3(meta: dict[str, Any] | None, assume_units: str | None) -> float | None:
    """Mesh volume in cm3 only when the unit is explicit (3MF) or the operator said to assume one (STL/OBJ units are unknown)."""
    meta = meta or {}
    vol = meta.get("volume")
    if not isinstance(vol, (int, float)) or vol <= 0:
        return None
    unit = meta.get("units")
    if unit in (None, "unknown"):
        unit = {"mm": "millimeter", "cm": "centimeter", "in": "inch"}.get(assume_units or "", None)
    f = _UNIT_TO_CM3_PER_UNIT3.get(unit or "")
    return None if f is None else float(vol) * f


@dataclass
class Evidence:
    """Everything beyond the path that can score a pair. Built once per matching run by evidence.load_evidence()."""
    product_text: dict[int, set[str]] = field(default_factory=dict)      # product id -> tokens of its image caption
    asset_text: dict[str, set[str]] = field(default_factory=dict)        # asset sha -> tokens of its render caption
    verdicts: dict[tuple[int, str], tuple[str, float, str | None]] = field(default_factory=dict)  # (product id, asset sha)
    product_weights_g: dict[int, list[float]] = field(default_factory=dict)
    asset_sliced_g: dict[str, float] = field(default_factory=dict)       # asset sha -> slicer-reported total grams
    asset_solid_g: dict[str, float] = field(default_factory=dict)        # asset sha -> volume * density (a ceiling, not a weight)


def tokens(text: str | None) -> list[str]:
    """Lower-cased alphanumeric tokens. Splits camelCase and letter/digit boundaries (DRG001 -> drg, 001)."""
    if not text:
        return []
    t = unicodedata.normalize("NFKD", text)
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = _ALNUM.sub(" ", _CAMEL.sub(" ", t))
    return [x for x in _SPLIT.split(t.lower()) if x]


def significant(toks: list[str], ignore: frozenset[str] | set[str]) -> list[str]:
    return [t for t in toks if t not in ignore and not (len(t) == 1 and t.isalpha())]


def contains_run(hay: list[str], needle: list[str]) -> bool:
    n = len(needle)
    if n == 0 or n > len(hay):
        return False
    return any(hay[i:i + n] == needle for i in range(len(hay) - n + 1))


def remove_run(hay: list[str], needle: list[str]) -> list[str]:
    """hay without the first contiguous occurrence of needle."""
    n = len(needle)
    for i in range(len(hay) - n + 1):
        if n and hay[i:i + n] == needle:
            return hay[:i] + hay[i + n:]
    return list(hay)


def similarity(a: list[str], b: list[str]) -> float:
    """0..1. 1.0 only when both token sets are identical; otherwise the better of token Dice and string ratio."""
    if not a or not b:
        return 0.0
    return _similarity(tuple(a), tuple(b))


@lru_cache(maxsize=262_144)
def _similarity(a: tuple[str, ...], b: tuple[str, ...]) -> float:
    # Pure function of the two token sequences; the same title/file-stem pairs recur constantly across a library,
    # and difflib dominated the profile (D15), so results are memoised.
    sa, sb = set(a), set(b)
    if sa == sb:
        return 1.0
    dice = 2 * len(sa & sb) / (len(sa) + len(sb))
    ratio = SequenceMatcher(None, " ".join(a), " ".join(b)).ratio()
    return max(dice, ratio)


# ---------------------------------------------------------------------------------- profiles

@dataclass
class ProductProfile:
    id: int
    title: str
    title_sig: list[str]
    handle_all: list[str]
    numeric_id: str | None
    skus: list[tuple[int, str, list[str]]]  # (variant_id, sku, all-tokens)
    tag_tokens: set[str]
    desc_tokens: set[str]
    caption_tokens: set[str] = field(default_factory=set)  # from the product image caption (vision), if any

    @property
    def query_keys(self) -> set[str]:
        keys = set(self.title_sig) | {t for t in self.handle_all if len(t) > 1} | self.caption_tokens
        for _, _, toks in self.skus:
            keys |= {t for t in toks if len(t) > 1 or t.isdigit()}
        if self.numeric_id:
            keys.add(self.numeric_id)
        return keys


@dataclass
class AssetProfile:
    id: int
    sha: str | None
    filename: str
    virtual_path: str
    is_entry: bool
    stem_all: list[str]
    stem_sig: list[str]
    comps_all: list[list[str]]  # closest folder first
    comps_sig: list[list[str]]
    caption_tokens: set[str] = field(default_factory=set)  # from the render caption (vision), if any

    @property
    def keys(self) -> set[str]:
        k = set(self.stem_all) | self.caption_tokens
        for c in self.comps_sig:
            k |= set(c)
        return k

    @property
    def path_sig(self) -> set[str]:
        s = set(self.stem_sig)
        for c in self.comps_sig:
            s |= set(c)
        return s


def ignore_set(cfg: MatchingConfig) -> frozenset[str]:
    return NOISE_TOKENS | {t.lower() for t in cfg.extra_ignore_tokens}


def build_product_profile(p: Any, variants: list[Any], cfg: MatchingConfig, ev: "Evidence | None" = None) -> ProductProfile:
    ign = ignore_set(cfg)
    numeric = None
    tail = (p.shopify_gid or "").rsplit("/", 1)[-1]
    if tail.isdigit() and len(tail) >= 6:
        numeric = tail
    pool = list(p.tags_json or []) + [c.get("title") for c in (p.collections_json or []) if c.get("title")] + ([p.product_type] if p.product_type else [])
    title_sig = significant(tokens(p.title), ign)
    tag_tokens = {t for x in pool for t in significant(tokens(str(x)), ign)} - set(title_sig)
    desc = {t for t in significant(tokens(p.description), ign) if len(t) >= 4} - set(title_sig) - tag_tokens
    skus = [(v.id, v.sku, tokens(v.sku)) for v in variants if v.sku and v.remote_state == "present"]
    prof = ProductProfile(p.id, p.title, title_sig, tokens(p.handle), numeric, skus, tag_tokens, desc)
    if ev is not None:
        prof.caption_tokens = set(ev.product_text.get(p.id, ())) - set(title_sig)
    return prof


def build_asset_profile(a: Any, cfg: MatchingConfig, ev: "Evidence | None" = None) -> AssetProfile:
    ign = ignore_set(cfg)
    parts = [x for x in re.split(r"!/|[\\/]", a.virtual_path) if x]
    name = parts[-1] if parts else a.filename
    comps = [_ARCHIVE_SUFFIX.sub("", c) for c in reversed(parts[:-1])][:6]
    stem = os.path.splitext(name)[0]
    return AssetProfile(
        id=a.id, sha=a.sha256, filename=a.filename, virtual_path=a.virtual_path, is_entry=a.source_type == "archive_entry",
        stem_all=tokens(stem), stem_sig=significant(tokens(stem), ign),
        comps_all=[tokens(c) for c in comps], comps_sig=[significant(tokens(c), ign) for c in comps],
        caption_tokens=set(ev.asset_text.get(a.sha256 or "", ())) if ev is not None else set(),
    )


# ---------------------------------------------------------------------------------- scoring

@dataclass
class Signal:
    signal: str
    points: float
    max: float
    detail: str

    def as_dict(self) -> dict[str, Any]:
        return {"signal": self.signal, "points": round(self.points, 1), "max": self.max, "detail": self.detail}


@dataclass
class ScoreResult:
    asset: AssetProfile
    score: float
    raw: float
    signals: list[Signal] = field(default_factory=list)
    sku_variant_ids: list[int] = field(default_factory=list)
    identifier_hit: bool = False

    def points(self, name: str) -> float:
        return sum(s.points for s in self.signals if s.signal == name)

    def explanation(self) -> dict[str, Any]:
        return {"signals": [s.as_dict() for s in self.signals], "raw_total": round(self.raw, 1), "tier": tier(self.score, None)}


def tier(score: float, cfg: MatchingConfig | None) -> str:
    hi, rv, lo = (cfg.high_threshold, cfg.review_threshold, cfg.low_threshold) if cfg else (90, 70, 40)
    return "high" if score >= hi else "review" if score >= rv else "low" if score >= lo else "none"


def _floor(sim: float, floor: float) -> float:
    return 0.0 if sim <= floor else (sim - floor) / (1 - floor)


def _weight_signal(p: ProductProfile, a: AssetProfile, cfg: MatchingConfig, ev: Evidence | None, others: float) -> Signal:
    mx = cfg.weights.weight_consistency
    prod = (ev.product_weights_g.get(p.id) if ev is not None else None) or []
    if not prod:
        return Signal("weight_consistency", 0, mx, "no weight set on the product's variants in Shopify")
    sha = a.sha or ""
    sliced = ev.asset_sliced_g.get(sha) if ev is not None else None
    solid = ev.asset_solid_g.get(sha) if ev is not None else None
    tol = cfg.weight_tolerance
    if sliced:
        rel = min(abs(wt - sliced) / sliced for wt in prod)
        frac = 1.0 if rel <= tol else max(0.0, 1.0 - (rel - tol) / (2 * tol))
        pts, detail = mx * frac, f"Shopify weight {min(prod, key=lambda x: abs(x - sliced)):.0f} g vs slicer-reported {sliced:.0f} g ({rel:.0%} apart)"
    elif solid:
        lo, hi = cfg.weight_infill_min_fraction * solid, solid
        ok = any(lo * (1 - tol) <= wt <= hi * (1 + tol) for wt in prod)
        pts = mx * 0.4 if ok else 0.0
        detail = (f"Shopify weight {'is' if ok else 'is not'} within the {lo:.0f}-{hi:.0f} g range implied by the mesh volume "
                  f"(an estimate from volume x {cfg.weight_assumed_density_g_cm3} g/cm3)")
    else:
        return Signal("weight_consistency", 0, mx, "no sliced weight or usable mesh volume for this file")
    if others < cfg.weight_min_other_points:
        return Signal("weight_consistency", 0, mx, f"not counted: other signals total {others:.0f} < {cfg.weight_min_other_points:.0f}; {detail}")
    return Signal("weight_consistency", pts, mx, detail)


def score_pair(p: ProductProfile, a: AssetProfile, cfg: MatchingConfig, ev: Evidence | None = None) -> ScoreResult:
    w = cfg.weights
    ignore = ignore_set(cfg)
    res = ScoreResult(a, 0.0, 0.0)
    sig = res.signals

    # 1. exact SKU (any variant SKU as a whole token run, in the file name or a parent folder)
    stem_all = list(a.stem_all)  # identifier tokens are removed from here so "SKU_Title" compares as "Title"
    best, where, hits = 0.0, "", []
    for vid, sku, stoks in p.skus:
        if len("".join(stoks)) < 3:
            continue
        if contains_run(a.stem_all, stoks):
            hits.append((vid, w.exact_sku, f"SKU {sku} found in file name"))
            stem_all = remove_run(stem_all, stoks)
        elif any(contains_run(c, stoks) for c in a.comps_all):
            hits.append((vid, w.exact_sku * 0.75, f"SKU {sku} found in a parent folder name"))
    if hits:
        best = max(h[1] for h in hits)
        top = [h for h in hits if h[1] == best]
        where = top[0][2] + (f" (+{len(top) - 1} more variants)" if len(top) > 1 else "")
        res.sku_variant_ids = [h[0] for h in top]
        res.identifier_hit = True
        sig.append(Signal("exact_sku", best, w.exact_sku, where))
    else:
        sig.append(Signal("exact_sku", 0, w.exact_sku, "no variant SKU found in the path"))

    # 2. product identifier: Shopify numeric id, or a *distinctive* handle as a whole token run.
    #    A handle that is just the slugified title adds no information beyond the title signals, so it is ignored.
    #    Only the numeric id counts as a strong identifier for auto-confirmation (handles never do).
    pid, detail = 0.0, "no product id or handle found in the path"
    handle_sig = significant(p.handle_all, ignore)
    handle_distinct = bool(handle_sig) and set(handle_sig) != set(p.title_sig)
    if p.numeric_id and (p.numeric_id in a.stem_all or any(p.numeric_id in c for c in a.comps_all)):
        pid, detail = w.product_identifier, f"Shopify product id {p.numeric_id} found in the path"
        res.identifier_hit = True
        stem_all = [t for t in stem_all if t != p.numeric_id]
    elif handle_distinct and (len(p.handle_all) >= 2 or (len(p.handle_all) == 1 and len(p.handle_all[0]) >= 5
                                                         and any(c.isdigit() for c in p.handle_all[0]))):
        if contains_run(a.stem_all, p.handle_all):
            pid, detail = w.product_identifier, "product handle (differs from the title) matches the file name"
        elif any(contains_run(c, p.handle_all) for c in a.comps_all):
            pid, detail = w.product_identifier * 0.75, "product handle (differs from the title) matches a parent folder name"
    sig.append(Signal("product_identifier", pid, w.product_identifier, detail))

    # 3. file name similarity (+ exact title bonus)
    stem_sig = significant(stem_all, ignore)
    fs = similarity(p.title_sig, stem_sig)
    pts = w.filename_similarity * _floor(fs, cfg.similarity_floor)
    sig.append(Signal("filename_similarity", pts, w.filename_similarity, f"similarity {fs:.2f} between title and file name"))
    exact = bool(p.title_sig) and fs == 1.0
    sig.append(Signal("exact_title", w.exact_title_bonus if exact else 0, w.exact_title_bonus,
                      "normalised file name equals the product title" if exact else "file name is not the product title"))

    # 4. folder name similarity (closest three folders, closer = slightly more weight)
    best_f, best_i = 0.0, -1
    for i, comp in enumerate(a.comps_sig[:3]):
        s = similarity(p.title_sig, comp) * DECAY[i]
        if s > best_f:
            best_f, best_i = s, i
    fpts = w.folder_similarity * _floor(best_f, cfg.similarity_floor)
    sig.append(Signal("folder_similarity", fpts, w.folder_similarity,
                      f"similarity {best_f:.2f} with folder '{' '.join(a.comps_sig[best_i])}'" if best_i >= 0
                      else "no comparable folder name"))

    # 5. tags / product type found in the path (title words excluded to avoid double counting)
    matched_tags = sorted(p.tag_tokens & a.path_sig)
    tpts = w.tag_similarity * min(1.0, len(matched_tags) / 2)
    sig.append(Signal("tag_similarity", tpts, w.tag_similarity,
                      f"tags/type in path: {', '.join(matched_tags)}" if matched_tags else "no tag words in the path"))

    # 6. description words found in the path
    matched_desc = sorted(p.desc_tokens & a.path_sig)
    dpts = w.description_similarity * min(1.0, len(matched_desc) / 3)
    sig.append(Signal("description_similarity", dpts, w.description_similarity,
                      f"description words in path: {', '.join(matched_desc[:6])}" if matched_desc
                      else "no description words in the path"))

    # 7. image caption: what a vision model says the rendered model *is*, against the product's words and photo caption
    if a.caption_tokens:
        want = set(p.title_sig) | p.tag_tokens | p.caption_tokens
        hit = sorted(want & a.caption_tokens)
        ipts = w.image_caption * min(1.0, len(hit) / 3)
        sig.append(Signal("image_caption", ipts, w.image_caption,
                          f"render caption shares: {', '.join(hit)}" if hit else "render caption shares no words with the product"))
    else:
        sig.append(Signal("image_caption", 0, w.image_caption, "no render caption yet (run visual matching)"))

    # 8. vision-model verdict on (product photo, model render). The model's confidence is its own number, not a probability.
    verdict = ev.verdicts.get((p.id, a.sha or "")) if ev is not None else None
    if verdict is None:
        sig.append(Signal("ai_semantic", 0, w.ai_semantic, "no vision verdict yet (run visual matching)"))
    else:
        same, conf, why = verdict
        factor = {"yes": 1.0, "unsure": 0.25}.get(same, 0.0)
        note = f" - model said: {why[:160]}" if why else ""
        sig.append(Signal("ai_semantic", w.ai_semantic * factor * conf, w.ai_semantic,
                          f"vision model: same object = {same} (its confidence {conf:.2f}){note}"))

    # 9. weight consistency: corroborating only (many files have a plausible weight), so it needs other evidence first.
    others = sum(x.points for x in sig)
    sig.append(_weight_signal(p, a, cfg, ev, others))

    res.raw = sum(s.points for s in sig)
    res.score = round(min(100.0, res.raw), 1)
    return res
