"""User decisions: confirm, reject, manual link, remove, and per-product flags. Everything is audited."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import utcnow
from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.asset import Asset
from app.models.audit_log import record_audit
from app.models.matching import PRODUCT_FLAGS, RELATIONSHIP_TYPES, ProductAsset, ProductMatchState
from app.models.product import Product, Variant


def _get_link(s: Session, link_id: int) -> ProductAsset:
    row = s.get(ProductAsset, link_id)
    if row is None:
        raise NotFoundError(f"Match {link_id} not found")
    return row


def _check_rel(rel: str | None) -> str:
    rel = rel or "primary_model"
    if rel not in RELATIONSHIP_TYPES:
        raise InvalidOperationError(f"relationship_type must be one of {', '.join(RELATIONSHIP_TYPES)}")
    return rel


def confirm(s: Session, link_id: int, actor: str = "user", relationship_type: str | None = None,
            variant_id: int | None = None, set_variant: bool = False) -> ProductAsset:
    row = _get_link(s, link_id)
    if row.status == "rejected":
        raise InvalidOperationError("This match was rejected; link the asset manually to override that decision")
    row.status, row.is_confirmed, row.confirmed_by = "confirmed", True, actor
    if relationship_type:
        row.relationship_type = _check_rel(relationship_type)
    if set_variant:
        _check_variant(s, row.product_id, variant_id)
        row.variant_id = variant_id
    record_audit(s, actor_type="user", actor_id=actor, action="matching.confirm", resource_type="product_asset",
                 resource_id=row.id, operation={"product_id": row.product_id, "asset_id": row.asset_id},
                 result={"score": row.match_score, "relationship_type": row.relationship_type})
    s.commit()
    return row


def reject(s: Session, link_id: int, actor: str = "user") -> ProductAsset:
    row = _get_link(s, link_id)
    row.status, row.is_confirmed, row.confirmed_by = "rejected", False, actor
    record_audit(s, actor_type="user", actor_id=actor, action="matching.reject", resource_type="product_asset",
                 resource_id=row.id, operation={"product_id": row.product_id, "asset_id": row.asset_id})
    s.commit()
    return row


def _check_variant(s: Session, product_id: int, variant_id: int | None) -> None:
    if variant_id is None:
        return
    v = s.get(Variant, variant_id)
    if v is None or v.product_id != product_id:
        raise InvalidOperationError("variant does not belong to this product")


def link_manual(s: Session, product_id: int, asset_id: int, relationship_type: str | None = None,
                variant_id: int | None = None, actor: str = "user", commit: bool = True) -> ProductAsset:
    """Establish a confirmed relationship by hand (also overrides an earlier rejection)."""
    if s.get(Product, product_id) is None:
        raise NotFoundError(f"Product {product_id} not found")
    if s.get(Asset, asset_id) is None:
        raise NotFoundError(f"Asset {asset_id} not found")
    _check_variant(s, product_id, variant_id)
    rel = _check_rel(relationship_type)  # validate before anything is added to the session
    row = s.scalar(select(ProductAsset).where(ProductAsset.product_id == product_id, ProductAsset.asset_id == asset_id,
                                              ProductAsset.variant_id.is_(None) if variant_id is None
                                              else ProductAsset.variant_id == variant_id))
    if row is None:
        row = ProductAsset(product_id=product_id, asset_id=asset_id, variant_id=variant_id)
        s.add(row)
    row.relationship_type = rel
    row.match_method, row.status, row.is_confirmed, row.confirmed_by = "manual", "confirmed", True, actor
    row.match_score = 100.0
    row.explanation_json = {"signals": [{"signal": "manual", "points": 100, "max": 100,
                                         "detail": "linked by the user"}], "tier": "manual"}
    s.flush()
    record_audit(s, actor_type="user", actor_id=actor, action="matching.link", resource_type="product_asset",
                 resource_id=row.id, operation={"product_id": product_id, "asset_id": asset_id,
                                                 "variant_id": variant_id, "relationship_type": row.relationship_type})
    if commit:
        s.commit()
    return row


def remove(s: Session, link_id: int, actor: str = "user") -> ProductAsset:
    """Undo a confirmation. The row is kept as 'rejected' so the pair is not suggested again."""
    row = _get_link(s, link_id)
    if row.status != "confirmed":
        raise InvalidOperationError("Only confirmed links can be removed")
    return reject(s, link_id, actor)


def set_flag(s: Session, product_id: int, flag: str, note: str | None = None, actor: str = "user") -> ProductMatchState:
    if flag not in PRODUCT_FLAGS:
        raise InvalidOperationError(f"flag must be one of {', '.join(PRODUCT_FLAGS)}")
    if s.get(Product, product_id) is None:
        raise NotFoundError(f"Product {product_id} not found")
    st = s.get(ProductMatchState, product_id) or ProductMatchState(product_id=product_id)
    st.flag, st.note = flag, note
    s.add(st)
    record_audit(s, actor_type="user", actor_id=actor, action="matching.flag", resource_type="product",
                 resource_id=product_id, operation={"flag": flag, "note": note})
    s.commit()
    return st


def clear_flag(s: Session, product_id: int, actor: str = "user") -> None:
    st = s.get(ProductMatchState, product_id)
    if st is None or not st.flag:
        raise NotFoundError("Product has no flag")
    st.flag, st.note = None, None
    record_audit(s, actor_type="user", actor_id=actor, action="matching.unflag", resource_type="product",
                 resource_id=product_id)
    s.commit()


# ---------------------------------------------------------------------------------- LLM response schema (spec 8.5)

class LLMMatchAssessment(BaseModel):
    """Structured answer the local LLM must return (used from Phase 6). Validated, never trusted."""

    product_id: str
    candidate_asset_ids: list[str]
    recommended_asset_id: str | None = None
    reasoning_summary: str = Field(max_length=1000)
    confidence: float = Field(ge=0.0, le=1.0)
    requires_review: bool = True

    @field_validator("recommended_asset_id")
    @classmethod
    def _blank_to_none(cls, v: str | None) -> str | None:
        return v or None


def validate_llm_assessment(raw: dict[str, Any], product_gid: str, allowed_asset_ids: set[str]) -> LLMMatchAssessment:
    """Parse and constrain an LLM answer: it may only refer to the product and candidates it was given.
    The confidence is the model's own number, not a calibrated probability; callers must not treat it as one."""
    a = LLMMatchAssessment.model_validate(raw)
    if a.product_id != product_gid:
        raise InvalidOperationError("LLM answered for a different product")
    unknown = (set(a.candidate_asset_ids) | ({a.recommended_asset_id} if a.recommended_asset_id else set())) - allowed_asset_ids
    if unknown:
        raise InvalidOperationError(f"LLM referenced assets that were not offered: {sorted(unknown)}")
    return a
