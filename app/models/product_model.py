"""Product Model (milestone 3): the owner's saved answer to "which file, and which objects in it, are ONE product", the colour slots that
product needs, and each variant's filament for every slot. Joints, plates and render scenes build on this later."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, UTCDateTime, utcnow


class ProductModel(Base):
    __tablename__ = "product_models"

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), unique=True)
    asset_id: Mapped[int | None] = mapped_column(ForeignKey("assets.id", ondelete="SET NULL"), index=True)
    asset_sha256: Mapped[str | None] = mapped_column(String(64))      # the file's hash when the objects were chosen; a change makes it stale
    objects_json: Mapped[list | None] = mapped_column(JSON)           # [{"object_id": n, "quantity": k}]: objects (in that file) that together are ONE product
    notes: Mapped[str | None] = mapped_column(Text)
    file_filaments_json: Mapped[list | None] = mapped_column(JSON)    # the model file's own filaments [{number, colour, type, density_g_cm3, name}]; these ARE the colour slots (D66)
    slot_placeholders_json: Mapped[dict | None] = mapped_column(JSON) # file filament number (as text) -> id of the hidden placeholder filament made for it
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class ColourSlot(Base):
    """A filament the model needs (e.g. "body", "eyes"). `placeholder_filament_id` supplies default values while a variant leaves it unfilled."""

    __tablename__ = "colour_slots"
    __table_args__ = (UniqueConstraint("product_model_id", "name", name="uq_colour_slot_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    product_model_id: Mapped[int] = mapped_column(ForeignKey("product_models.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    object_ids_json: Mapped[list | None] = mapped_column(JSON)        # objects (in the product) printed in this colour; empty = not assigned yet
    placeholder_filament_id: Mapped[int | None] = mapped_column(ForeignKey("filaments.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class VariantColourMap(Base):
    """Which library filament a variant uses for a colour slot. No row (or a null filament) = the slot is unfilled (placeholder defaults)."""

    __tablename__ = "variant_colour_maps"
    __table_args__ = (UniqueConstraint("variant_id", "colour_slot_id", name="uq_variant_colour_slot"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    variant_id: Mapped[int] = mapped_column(ForeignKey("variants.id", ondelete="CASCADE"), index=True)
    colour_slot_id: Mapped[int] = mapped_column(ForeignKey("colour_slots.id", ondelete="CASCADE"), index=True)
    filament_id: Mapped[int | None] = mapped_column(ForeignKey("filaments.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class VariantPaintMap(Base):
    """Which library filament a variant uses for filament N of the model file's own paint (project filament N = extruder N when painted colours
    are carried into the plate, DECISIONS D43/D44). No row (or a null filament) = unfilled: costed at the fallback price/density."""

    __tablename__ = "variant_paint_maps"
    __table_args__ = (UniqueConstraint("variant_id", "paint_filament", name="uq_variant_paint_filament"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    variant_id: Mapped[int] = mapped_column(ForeignKey("variants.id", ondelete="CASCADE"), index=True)
    paint_filament: Mapped[int] = mapped_column(Integer)              # 1-based filament number in the model file
    filament_id: Mapped[int | None] = mapped_column(ForeignKey("filaments.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class ProductJoint(Base):
    """A joint *candidate* found between two parts of one object of the product model, and the owner's decision about it (milestone 3 slice 3a).

    Measurements come from `app.services.assisted.joints` and are heuristics; `status` is the owner's call: candidate (undecided), confirmed or
    rejected. A re-detect refreshes measurements but never overrides a decision. `owner_kind` is what the owner says the joint really is when
    that differs from the detector's guess.
    """

    __tablename__ = "product_joints"
    __table_args__ = (UniqueConstraint("product_model_id", "object_id", "key", name="uq_product_joint_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    product_model_id: Mapped[int] = mapped_column(ForeignKey("product_models.id", ondelete="CASCADE"), index=True)
    object_id: Mapped[int] = mapped_column(Integer)
    key: Mapped[str] = mapped_column(String(24))
    kind: Mapped[str] = mapped_column(String(20))                      # revolute | spherical | contact (detector's guess)
    owner_kind: Mapped[str | None] = mapped_column(String(20))         # the owner's correction, if any
    status: Mapped[str] = mapped_column(String(12), default="candidate")
    object_b_id: Mapped[int | None] = mapped_column(Integer)           # set only for a joint BETWEEN two separate objects (D71): object_id = the ball's object, this = the socket's
    assembly_json: Mapped[dict | None] = mapped_column(JSON)           # between-objects only: {"mode": "printed" | "aligned"} how the socket's object sits on the ball when assembled
    part_a: Mapped[int] = mapped_column(Integer)
    part_b: Mapped[int] = mapped_column(Integer)
    part_a_name: Mapped[str | None] = mapped_column(String(200))
    part_b_name: Mapped[str | None] = mapped_column(String(200))
    centre_json: Mapped[list | None] = mapped_column(JSON)             # [x, y, z] mm, object space
    axis_json: Mapped[list | None] = mapped_column(JSON)               # unit vector (revolute only)
    radius_a_mm: Mapped[float | None] = mapped_column()
    radius_b_mm: Mapped[float | None] = mapped_column()
    clearance_mm: Mapped[float | None] = mapped_column()
    confidence: Mapped[float] = mapped_column(default=0.0)             # heuristic score 0..1, NOT a probability
    alternatives_json: Mapped[list | None] = mapped_column(JSON)
    evidence_json: Mapped[dict | None] = mapped_column(JSON)
    overlay_json: Mapped[list | None] = mapped_column(JSON)            # a few contact points for the viewer
    seen_in_last_run: Mapped[bool] = mapped_column(default=True)
    source_sha256: Mapped[str | None] = mapped_column(String(64))      # the file hash these measurements came from
    notes: Mapped[str | None] = mapped_column(Text)
    limit_min_deg: Mapped[float | None] = mapped_column()            # owner-set range of motion (degrees, rest pose = 0); null = no limit (D45)
    limit_max_deg: Mapped[float | None] = mapped_column()
    detected_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class ProductPose(Base):
    """A named pose of one object of the product model: joint values (degrees) the owner set in the movement preview, saved by name so the render
    scene (milestone 4) can reuse it. `values_json` maps joint id (as text) -> angle or [x, y, z]. A pose whose joints are no longer confirmed is
    shown as stale, not deleted (DECISIONS D45)."""

    __tablename__ = "product_poses"
    __table_args__ = (UniqueConstraint("product_model_id", "object_id", "name", name="uq_product_pose_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    product_model_id: Mapped[int] = mapped_column(ForeignKey("product_models.id", ondelete="CASCADE"), index=True)
    object_id: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(120))
    root_part: Mapped[int | None] = mapped_column(Integer)
    values_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class ProductCamera(Base):
    """A camera the owner set up in Blender and Forge read back from the render scene (0.32.0, D63): where it is, its lens and the picture size.
    Replaced by name when read again. A render can use one of these or Forge's automatic three-quarter view."""

    __tablename__ = "product_cameras"
    __table_args__ = (UniqueConstraint("product_model_id", "name", name="uq_product_camera_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    product_model_id: Mapped[int] = mapped_column(ForeignKey("product_models.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(8), default="PERSP")                # PERSP or ORTHO
    lens_mm: Mapped[float | None] = mapped_column(Float)
    sensor_mm: Mapped[float | None] = mapped_column(Float)
    ortho_scale: Mapped[float | None] = mapped_column(Float)
    location_json: Mapped[list] = mapped_column(JSON)                            # [x, y, z] in the scene, millimetres
    quaternion_json: Mapped[list] = mapped_column(JSON)                          # [w, x, y, z], world rotation
    resolution_x: Mapped[int | None] = mapped_column(Integer)
    resolution_y: Mapped[int | None] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(16), default="blender")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class ProductConnection(Base):
    """A ball-and-socket connection the owner chose and Forge solved with `connect_joints` (D74).

    It describes how separate objects sit when ASSEMBLED, for the preview and the Blender scene only. Slicing, layer data and everything saved about the
    print keep using the objects' original places and orientations in the file."""

    __tablename__ = "product_connections"

    id: Mapped[int] = mapped_column(primary_key=True)
    product_model_id: Mapped[int] = mapped_column(ForeignKey("product_models.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    plate: Mapped[int] = mapped_column(Integer, default=1)
    body_ids_json: Mapped[list] = mapped_column(JSON)                  # ids the owner chose: "6" = object 6, "4/2" = part 2 of object 4
    appendage_ids_json: Mapped[list] = mapped_column(JSON)
    params_json: Mapped[dict | None] = mapped_column(JSON)             # radius_tolerance, match_facing
    result_json: Mapped[dict] = mapped_column(JSON)                    # what connect_joints returned (relative positions, pivot, axis, world_transform, poses_before)
    asset_sha256: Mapped[str | None] = mapped_column(String(64))       # the file it was solved on; a change makes it stale
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
