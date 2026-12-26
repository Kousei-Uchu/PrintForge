"""Printers, filaments, normalised print statistics, production costs (spec 15.5-15.10, 11)."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import UniqueConstraint, JSON, Boolean, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, UTCDateTime, utcnow
from app.models.product import DecimalText


class Printer(Base):
    __tablename__ = "printers"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    manufacturer: Mapped[str | None] = mapped_column(String(100))
    model: Mapped[str | None] = mapped_column(String(100))
    variant: Mapped[str | None] = mapped_column(String(100))
    nozzle_diameter_mm: Mapped[float | None] = mapped_column(Float)
    build_volume_x: Mapped[float | None] = mapped_column(Float)
    build_volume_y: Mapped[float | None] = mapped_column(Float)
    build_volume_z: Mapped[float | None] = mapped_column(Float)
    slicer_backend: Mapped[str | None] = mapped_column(String(16))
    slicer_profile_id: Mapped[int | None] = mapped_column(ForeignKey("slicer_profiles.id", ondelete="SET NULL"))
    # Machine cost inputs (spec 11.3/11.4). None = not configured; never defaulted to zero.
    average_power_w: Mapped[float | None] = mapped_column(Float)
    purchase_price: Mapped[Decimal | None] = mapped_column(DecimalText)
    lifetime_operating_hours: Mapped[float | None] = mapped_column(Float)
    maintenance_per_hour: Mapped[Decimal | None] = mapped_column(DecimalText)
    currency: Mapped[str] = mapped_column(String(3), default="AUD")
    notes: Mapped[str | None] = mapped_column(Text)
    # Telemetry / printer connection (total print time tracking)
    connection_type: Mapped[str | None] = mapped_column(String(32))          # 'moonraker' | 'bambu_cloud' | null
    connection_url: Mapped[str | None] = mapped_column(String(500))          # Moonraker base URL, e.g. http://192.168.1.50:7125
    connection_config_json: Mapped[dict | None] = mapped_column(JSON)        # e.g. {"serial":"...","access_token":"..."} (secrets)
    total_print_seconds: Mapped[float | None] = mapped_column(Float)         # cumulative tracked print time
    telemetry_last_synced_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    telemetry_last_error: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class Filament(Base):
    """A filament as bought. `spool_weight_g` is the NET usable filament mass (spec 9.7), not spool+filament."""

    __tablename__ = "filaments"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    manufacturer: Mapped[str | None] = mapped_column(String(100))
    brand: Mapped[str | None] = mapped_column(String(100))
    material_type: Mapped[str | None] = mapped_column(String(32), index=True)
    material_variant: Mapped[str | None] = mapped_column(String(64))
    colour_name: Mapped[str | None] = mapped_column(String(64))
    colour_hex: Mapped[str | None] = mapped_column(String(9))
    diameter_mm: Mapped[float | None] = mapped_column(Float)
    density_g_cm3: Mapped[float | None] = mapped_column(Float)
    spool_weight_g: Mapped[float | None] = mapped_column(Float)
    remaining_weight_g: Mapped[float | None] = mapped_column(Float)
    spool_price: Mapped[Decimal | None] = mapped_column(DecimalText)
    currency: Mapped[str] = mapped_column(String(3), default="AUD")
    slicer_profile_id: Mapped[int | None] = mapped_column(ForeignKey("slicer_profiles.id", ondelete="SET NULL"))
    # Filament library (0.11): how the filament looks, where it came from, and the generated Blender material recipe.
    url: Mapped[str | None] = mapped_column(String(1000))
    spool_count: Mapped[int | None] = mapped_column(Integer)
    transmission_distance_mm: Mapped[float | None] = mapped_column(Float)   # thickness that passes ~10% of light (Forge's convention)
    reflectivity: Mapped[float | None] = mapped_column(Float)               # 0..1 specular strength
    roughness: Mapped[float | None] = mapped_column(Float)                  # 0..1
    finish: Mapped[str | None] = mapped_column(String(32))                  # matte | satin | glossy | silk | metallic | translucent
    is_placeholder: Mapped[bool] = mapped_column(Boolean, default=False)    # default values used when a colour slot is unfilled
    is_hidden: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")   # made by Assisted mode for a colour slot with no library filament; never listed
    notes: Mapped[str | None] = mapped_column(Text)
    property_origins_json: Mapped[dict | None] = mapped_column(JSON)        # property -> claimed | measured | estimated
    material_json: Mapped[dict | None] = mapped_column(JSON)                # generated recipe, saved with the filament
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class FilamentSlicerProfile(Base):
    """The slicer's own filament preset for a filament on a given printer (name + the preset JSON)."""

    __tablename__ = "filament_slicer_profiles"
    __table_args__ = (UniqueConstraint("filament_id", "printer_id", "slicer", name="uq_filament_slicer_profile"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    filament_id: Mapped[int] = mapped_column(ForeignKey("filaments.id", ondelete="CASCADE"), index=True)
    printer_id: Mapped[int | None] = mapped_column(ForeignKey("printers.id", ondelete="CASCADE"))   # null = any printer
    slicer: Mapped[str] = mapped_column(String(16), default="bambu_studio")
    profile_name: Mapped[str] = mapped_column(String(200))
    profile_json: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class SpoolType(Base):
    """A physical spool/tare type (empty spool). Used to compute net filament weight from gross."""

    __tablename__ = "spool_types"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    manufacturer: Mapped[str | None] = mapped_column(String(100))
    material: Mapped[str | None] = mapped_column(String(64))          # e.g. plastic, cardboard, metal
    empty_weight_g: Mapped[float] = mapped_column(Float)             # tare weight
    notes: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class FilamentSpool(Base):
    """One physical spool of filament (ledger row)."""

    __tablename__ = "filament_spools"

    id: Mapped[int] = mapped_column(primary_key=True)
    filament_id: Mapped[int] = mapped_column(ForeignKey("filaments.id", ondelete="RESTRICT"), index=True)
    spool_type_id: Mapped[int | None] = mapped_column(ForeignKey("spool_types.id", ondelete="SET NULL"), index=True)
    barcode: Mapped[str | None] = mapped_column(String(128), unique=True, index=True)
    label: Mapped[str | None] = mapped_column(String(200))           # human-friendly ID/label
    gross_weight_g: Mapped[float | None] = mapped_column(Float)      # measured gross (spool + filament)
    tare_weight_g: Mapped[float | None] = mapped_column(Float)        # snapshot/override; defaults from spool type
    net_weight_g: Mapped[float | None] = mapped_column(Float)        # remaining filament mass (gross - tare) or manual
    initial_net_weight_g: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(32), default="sealed", index=True)  # sealed|open|empty|retired|lost
    location: Mapped[str | None] = mapped_column(String(200))
    notes: Mapped[str | None] = mapped_column(Text)
    last_weighed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    opened_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class PrintStatistics(Base):
    """Immutable, slicer-independent statistics for one successful slice (spec 15.9). Never updated or overwritten."""

    __tablename__ = "print_statistics"

    id: Mapped[int] = mapped_column(primary_key=True)
    slice_job_id: Mapped[int] = mapped_column(ForeignKey("slice_jobs.id"), unique=True)
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id", ondelete="SET NULL"), index=True)
    asset_id: Mapped[int | None] = mapped_column(ForeignKey("assets.id", ondelete="SET NULL"), index=True)
    printer_id: Mapped[int | None] = mapped_column(ForeignKey("printers.id", ondelete="SET NULL"), index=True)
    schema_version: Mapped[int] = mapped_column(Integer, default=1)
    estimated_time_seconds: Mapped[float | None] = mapped_column(Float)
    layer_count: Mapped[int | None] = mapped_column(Integer)
    plate_count: Mapped[int | None] = mapped_column(Integer)
    total_filament_weight_g: Mapped[float | None] = mapped_column(Float)
    total_filament_length_mm: Mapped[float | None] = mapped_column(Float)
    total_filament_volume_cm3: Mapped[float | None] = mapped_column(Float)
    filament_usage_json: Mapped[list | None] = mapped_column(JSON)
    raw_statistics_json: Mapped[dict | None] = mapped_column(JSON)
    layer_heights_json: Mapped[dict | None] = mapped_column(JSON)    # plate file -> {"layers", "runs": [[height_mm, count], ...], "total_height_mm"} from the sliced G-code
    configuration_json: Mapped[dict | None] = mapped_column(JSON)
    provenance_json: Mapped[dict | None] = mapped_column(JSON)
    validation_json: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class ProductionCost(Base):
    """One cost calculation (spec 15.10). Immutable: a recalculation adds a new row, old ones stay reproducible."""

    __tablename__ = "production_costs"

    id: Mapped[int] = mapped_column(primary_key=True)
    statistics_id: Mapped[int] = mapped_column(ForeignKey("print_statistics.id"), index=True)
    slice_job_id: Mapped[int] = mapped_column(ForeignKey("slice_jobs.id"), index=True)
    # Set only when several products share one plate: the product this cost (a volume share of the plate) belongs to.
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id", ondelete="SET NULL"), index=True)
    currency: Mapped[str] = mapped_column(String(3))
    units: Mapped[int] = mapped_column(Integer, default=1)
    filament_cost: Mapped[Decimal | None] = mapped_column(DecimalText)
    electricity_cost: Mapped[Decimal | None] = mapped_column(DecimalText)
    machine_cost: Mapped[Decimal | None] = mapped_column(DecimalText)
    labour_cost: Mapped[Decimal | None] = mapped_column(DecimalText)
    consumables_cost: Mapped[Decimal | None] = mapped_column(DecimalText)
    packaging_cost: Mapped[Decimal | None] = mapped_column(DecimalText)
    parts_cost: Mapped[Decimal | None] = mapped_column(DecimalText)   # additional parts (milestone 2)
    waste_cost: Mapped[Decimal | None] = mapped_column(DecimalText)
    total_cost: Mapped[Decimal | None] = mapped_column(DecimalText)
    is_complete: Mapped[bool] = mapped_column(Boolean, default=False)
    calculation_inputs_json: Mapped[dict | None] = mapped_column(JSON)
    calculation_version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)


class ProductRecommendation(Base):
    """The product's current recommended production configuration (spec 10.5); history lives in print_statistics."""

    __tablename__ = "product_recommendations"

    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), primary_key=True)
    statistics_id: Mapped[int] = mapped_column(ForeignKey("print_statistics.id"))
    note: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
