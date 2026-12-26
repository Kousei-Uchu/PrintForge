"""Candidate generation and suggestion persistence.

Candidates come from an inverted token index over available mesh/CAD assets, so cost scales with the number of
plausible candidates, not products x assets. Scoring is deterministic (scoring.py). Suggestions are *derived*
data and are regenerated on every run; confirmed and rejected links are user decisions and are never touched.
Identical-content files (same SHA-256) collapse into one suggestion that lists the other copies.
"""
from __future__ import annotations

import logging
import threading
from collections import defaultdict
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import MatchingConfig
from app.core.database import utcnow
from app.models.asset import Asset
from app.models.audit_log import record_audit
from app.models.matching import ProductAsset, ProductMatchState
from app.models.product import Product, Variant
from app.services.matching.evidence import load_evidence
from app.services.matching.scoring import (
    AssetProfile, Evidence, ScoreResult, build_asset_profile, build_product_profile, score_pair, tier,
)

log = logging.getLogger(__name__)
_RUN_LOCK = threading.Lock()
MAX_CANDIDATES_SCORED = 3000
METHOD_AUTO_SCORE, METHOD_AUTO_CONFIRM, METHOD_MANUAL = "auto_score", "auto_confirm", "manual"


class AssetIndex:
    def __init__(self, profiles: list[AssetProfile], max_posting: int):
        self.profiles = {p.id: p for p in profiles}
        self.max_posting = max_posting
        self.postings: dict[str, list[int]] = defaultdict(list)
        self.by_sha: dict[str, list[int]] = defaultdict(list)
        for p in profiles:
            for k in p.keys:
                self.postings[k].append(p.id)
            if p.sha:
                self.by_sha[p.sha].append(p.id)

    def candidates(self, keys: set[str]) -> list[int]:
        out: set[int] = set()
        lists = [self.postings[k] for k in keys if k in self.postings]
        for lst in lists:
            if len(lst) <= self.max_posting:
                out.update(lst)
        if not out and lists:
            # Every token is very common (e.g. a product called just "Dragon" in a library full of dragons):
            # fall back to the rarest token so such products still get candidates, bounded by the scoring cap.
            out.update(min(lists, key=len))
        return sorted(out)[:MAX_CANDIDATES_SCORED]


def load_index(session: Session, cfg: MatchingConfig, ev: Evidence | None = None) -> AssetIndex:
    rows = session.scalars(select(Asset).where(Asset.availability_status == "available",
                                               Asset.category.in_(cfg.categories)))
    return AssetIndex([build_asset_profile(a, cfg, ev) for a in rows], cfg.max_posting_list)


def _collapse(results: list[ScoreResult]) -> list[ScoreResult]:
    """One result per distinct content hash: the best score, preferring loose files, then the lowest id."""
    best: dict[Any, ScoreResult] = {}
    for r in results:
        key = r.asset.sha or f"id:{r.asset.id}"
        cur = best.get(key)
        rank = (-r.score, r.asset.is_entry, r.asset.id)
        if cur is None or rank < (-cur.score, cur.asset.is_entry, cur.asset.id):
            best[key] = r
    return sorted(best.values(), key=lambda r: (-r.score, r.asset.is_entry, r.asset.id))


def suggest(session: Session, cfg: MatchingConfig, product_ids: list[int] | None = None,
            include_confirmed: bool = False, actor_type: str = "user", actor_id: str | None = None) -> dict[str, Any]:
    """Generate/refresh suggestions. Returns run statistics. Commits once at the end."""
    if not _RUN_LOCK.acquire(blocking=False):
        from app.core.exceptions import InvalidOperationError
        raise InvalidOperationError("A matching run is already in progress")
    try:
        return _suggest(session, cfg, product_ids, include_confirmed, actor_type, actor_id)
    finally:
        _RUN_LOCK.release()


def _suggest(session, cfg, product_ids, include_confirmed, actor_type, actor_id) -> dict[str, Any]:
    ev = load_evidence(session, cfg, product_ids)
    index = load_index(session, cfg, ev)
    stmt = select(Product).where(Product.remote_state == "present")
    if product_ids:
        stmt = stmt.where(Product.id.in_(product_ids))
    products = list(session.scalars(stmt))
    ids = [p.id for p in products]
    variants: dict[int, list[Variant]] = defaultdict(list)
    existing: dict[int, list[ProductAsset]] = defaultdict(list)
    flags: dict[int, str | None] = {}
    if ids:
        for v in session.scalars(select(Variant).where(Variant.product_id.in_(ids))):
            variants[v.product_id].append(v)
        for r in session.scalars(select(ProductAsset).where(ProductAsset.product_id.in_(ids))):
            existing[r.product_id].append(r)
        flags = {s.product_id: s.flag for s in session.scalars(
            select(ProductMatchState).where(ProductMatchState.product_id.in_(ids)))}

    st = {"assets_indexed": len(index.profiles), "products_evaluated": 0, "skipped_flagged": 0, "skipped_confirmed": 0,
          "suggestions_created": 0, "suggestions_updated": 0, "suggestions_removed": 0, "auto_confirmed": 0,
          "high": 0, "review": 0, "low": 0, "no_candidates": 0}
    now = utcnow()

    for p in products:
        rows = existing.get(p.id, [])
        if flags.get(p.id):
            st["skipped_flagged"] += 1
            continue
        has_confirmed_primary = any(r.status == "confirmed" and r.relationship_type == "primary_model" for r in rows)
        if has_confirmed_primary and not include_confirmed:
            st["skipped_confirmed"] += 1
            continue
        st["products_evaluated"] += 1

        decided_assets = {r.asset_id for r in rows if r.status in ("confirmed", "rejected")}
        decided_shas = {index.profiles[a].sha for a in decided_assets if a in index.profiles and index.profiles[a].sha}
        profile = build_product_profile(p, variants.get(p.id, []), cfg, ev)
        scored = []
        for aid in index.candidates(profile.query_keys):
            if aid in decided_assets:
                continue
            ap = index.profiles[aid]
            if ap.sha and ap.sha in decided_shas:
                continue
            r = score_pair(profile, ap, cfg, ev)
            if r.score >= cfg.low_threshold:
                scored.append(r)
        results = _collapse(scored)[: cfg.max_suggestions_per_product]
        if not results:
            st["no_candidates"] += 1

        old = {(r.asset_id, r.variant_id): r for r in rows if r.status == "suggested"}
        keep: set[tuple[int, int | None]] = set()
        for i, r in enumerate(results):
            t = tier(r.score, cfg)
            st[t] += 1
            vid = r.sku_variant_ids[0] if len(r.sku_variant_ids) == 1 else None
            expl = r.explanation()
            expl["tier"] = t
            expl["duplicate_asset_ids"] = [x for x in index.by_sha.get(r.asset.sha or "", []) if x != r.asset.id][:20]
            expl["variant_ids_matched_by_sku"] = r.sku_variant_ids
            auto = False
            if (cfg.auto_confirm_enabled and i == 0 and t == "high" and r.identifier_hit and not has_confirmed_primary):
                runner = results[1].score if len(results) > 1 else 0.0
                auto = r.score - runner >= cfg.auto_confirm_margin
            key = (r.asset.id, vid)
            keep.add(key)
            row = old.get(key)
            if row is None:
                row = ProductAsset(product_id=p.id, variant_id=vid, asset_id=r.asset.id)
                session.add(row)
                st["suggestions_created"] += 1
            else:
                st["suggestions_updated"] += 1
            row.relationship_type = row.relationship_type or "primary_model"
            row.match_score, row.explanation_json = r.score, expl
            row.match_method = METHOD_AUTO_SCORE
            row.status, row.is_confirmed = "suggested", False
            if auto:
                row.status, row.is_confirmed = "confirmed", True
                row.match_method, row.confirmed_by = METHOD_AUTO_CONFIRM, "auto:matcher"
                st["auto_confirmed"] += 1
                record_audit(session, actor_type=actor_type, actor_id=actor_id, action="matching.auto_confirm",
                             resource_type="product", resource_id=p.id,
                             operation={"asset_id": r.asset.id, "score": r.score},
                             result={"signals": expl["signals"]})
        for key, row in old.items():
            if key not in keep:
                session.delete(row)
                st["suggestions_removed"] += 1

        state = session.get(ProductMatchState, p.id)
        if state is None:
            session.add(ProductMatchState(product_id=p.id, last_evaluated_at=now))
        else:
            state.last_evaluated_at = now

    record_audit(session, actor_type=actor_type, actor_id=actor_id, action="matching.suggest",
                 operation={"product_ids": product_ids, "include_confirmed": include_confirmed}, result=st)
    session.commit()
    return st


# ---------------------------------------------------------------------------------- derived status

def match_statuses(session: Session, product_ids: list[int], cfg: MatchingConfig | None = None) -> dict[int, str]:
    """confirmed | review | low_confidence | unmatched | not_evaluated | <flag>."""
    if not product_ids:
        return {}
    out = {pid: "not_evaluated" for pid in product_ids}
    for s in session.scalars(select(ProductMatchState).where(ProductMatchState.product_id.in_(product_ids))):
        if s.last_evaluated_at:
            out[s.product_id] = "unmatched"
        if s.flag:
            out[s.product_id] = s.flag
    best: dict[int, float] = {}
    confirmed: set[int] = set()
    for pid, status, score in session.execute(
            select(ProductAsset.product_id, ProductAsset.status, ProductAsset.match_score)
            .where(ProductAsset.product_id.in_(product_ids), ProductAsset.status.in_(("suggested", "confirmed")))):
        if status == "confirmed":
            confirmed.add(pid)
        else:
            best[pid] = max(best.get(pid, 0.0), score or 0.0)
    cfg_review, cfg_low = (cfg.review_threshold, cfg.low_threshold) if cfg else (70, 40)
    for pid, sc in best.items():
        if out[pid] in ("unmatched", "not_evaluated"):
            out[pid] = "review" if sc >= cfg_review else "low_confidence" if sc >= cfg_low else "unmatched"
    for pid in confirmed:
        if out[pid] not in ("no_local_model", "externally_manufactured", "excluded"):
            out[pid] = "confirmed"
    return out


# ---------------------------------------------------------------------------------- shortlist for visual verification

def shortlist(session: Session, cfg: MatchingConfig, product_id: int, k: int) -> list[ScoreResult]:
    """The k best undecided candidates for one product by current score, *including* those below the low threshold when a
    caption already links them to the product. Used to pick which pairs are worth a (slow) vision comparison."""
    ev = load_evidence(session, cfg, [product_id])
    index = load_index(session, cfg, ev)
    p = session.get(Product, product_id)
    if p is None:
        return []
    variants = list(session.scalars(select(Variant).where(Variant.product_id == product_id)))
    decided = {r.asset_id for r in session.scalars(select(ProductAsset).where(
        ProductAsset.product_id == product_id, ProductAsset.status.in_(("confirmed", "rejected"))))}
    decided_shas = {index.profiles[a].sha for a in decided if a in index.profiles and index.profiles[a].sha}
    profile = build_product_profile(p, variants, cfg, ev)
    scored = []
    for aid in index.candidates(profile.query_keys):
        ap = index.profiles[aid]
        if aid in decided or (ap.sha and ap.sha in decided_shas) or not ap.sha:
            continue
        r = score_pair(profile, ap, cfg, ev)
        if r.score > 0 and (r.score >= cfg.low_threshold or r.points("image_caption") > 0):
            scored.append(r)
    return _collapse(scored)[:k]
