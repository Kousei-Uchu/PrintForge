"""Visual matching data (derived, rebuildable): rendered thumbnails, product images, vision-model captions and verdicts.

Everything here is *evidence* for the matcher, never a decision. Captions and verdicts come from a local vision model
and are stored with the model name and prompt version so they can be regenerated; they are never presented as verified.
Thumbnails and captions are keyed by the file's SHA-256, so identical files share one thumbnail and one caption.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, UTCDateTime, utcnow


class AssetThumbnail(Base):
    __tablename__ = "asset_thumbnails"

    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(12), index=True)  # ok | failed | unsupported
    path: Mapped[str | None] = mapped_column(Text)               # relative to data/thumbnails
    reason: Mapped[str | None] = mapped_column(Text)
    renderer_version: Mapped[int] = mapped_column(Integer, default=1)
    source_asset_id: Mapped[int | None] = mapped_column(Integer)
    triangles_total: Mapped[int | None] = mapped_column(Integer)
    triangles_used: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class ProductImage(Base):
    """The product's featured image, downloaded once (allow-listed hosts only) and cached by content hash."""

    __tablename__ = "product_images"

    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), primary_key=True)
    url: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12), index=True)  # ok | failed | rejected
    sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    path: Mapped[str | None] = mapped_column(Text)               # relative to data/cache/product_images
    content_type: Mapped[str | None] = mapped_column(String(40))
    reason: Mapped[str | None] = mapped_column(Text)
    fetched_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class VisualDescription(Base):
    """A short caption + keywords for one image, from the vision model. subject_key: 'asset:<sha>' or 'product:<id>:<imgsha>'."""

    __tablename__ = "visual_descriptions"
    __table_args__ = (UniqueConstraint("subject_key", "model", "prompt_version"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(8), index=True)   # asset | product
    subject_key: Mapped[str] = mapped_column(String(120), index=True)
    caption: Mapped[str] = mapped_column(Text)
    object_type: Mapped[str | None] = mapped_column(String(120))
    keywords_json: Mapped[list | None] = mapped_column(JSON)
    model: Mapped[str] = mapped_column(String(120))
    prompt_version: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class VisionVerdict(Base):
    """The vision model's judgement of 'same object?' for one (product image, asset thumbnail) pair."""

    __tablename__ = "vision_verdicts"
    __table_args__ = (UniqueConstraint("product_id", "product_image_sha", "asset_sha", "model", "prompt_version"),
                      Index("ix_vision_verdicts_product", "product_id"))

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"))
    product_image_sha: Mapped[str] = mapped_column(String(64))
    asset_sha: Mapped[str] = mapped_column(String(64))
    same_object: Mapped[str] = mapped_column(String(8))        # yes | no | unsure
    confidence: Mapped[float] = mapped_column(Float)            # the model's own number: NOT a calibrated probability
    reason: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str] = mapped_column(String(120))
    prompt_version: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
