"""Import all models so Base.metadata is complete (used by Alembic and tests)."""
from app.models.agent import AgentApproval, AgentJob, AgentMemory, AgentMessage, AgentSession, AgentToolCall
from app.models.asset import Asset
from app.models.library import FileMove, ProjectGroup, UserScript
from app.models.audit_log import AuditLog, record_audit
from app.models.matching import ProductAsset, ProductMatchState
from app.models.product_model import ColourSlot, ProductCamera, ProductConnection, ProductJoint, ProductModel, ProductPose, VariantColourMap, VariantPaintMap
from app.models.consumables import Consumable, ConsumableOption, ConsumableStockEntry
from app.models.parts import Part, PartOption, PartStockEntry, ProductPartSlot, ProductPartSlotPart, VariantPartChoice
from app.models.production import Filament, FilamentSlicerProfile, PrintStatistics, Printer, ProductionCost, ProductRecommendation
from app.models.product import Product, ShopifySyncRun, Variant
from app.models.plates import PlateAnalysis
from app.models.visual import AssetThumbnail, ProductImage, VisionVerdict, VisualDescription
from app.models.writeback import ShopifyMetafieldState, ShopifyWritebackRun
from app.models.slicing import SlicerProfile, SliceJob
from app.models.scan import Archive, ScanError, ScanRun

__all__ = ["Consumable", "ConsumableOption", "ConsumableStockEntry", "ColourSlot", "ProductCamera", "ProductConnection", "ProductJoint", "ProductModel", "ProductPose", "VariantColourMap", "VariantPaintMap", "Part", "PartOption", "PartStockEntry", "ProductPartSlot", "ProductPartSlotPart", "VariantPartChoice", "PlateAnalysis", "AssetThumbnail", "ProductImage", "VisionVerdict", "VisualDescription", "ShopifyMetafieldState", "ShopifyWritebackRun", "AgentApproval", "AgentJob", "AgentMemory", "AgentMessage", "AgentSession", "AgentToolCall", "Filament", "FilamentSlicerProfile", "PrintStatistics", "Printer", "ProductionCost", "ProductRecommendation", "SlicerProfile", "SliceJob", "ProductAsset", "ProductMatchState", "Asset", "Archive", "AuditLog", "Product", "ScanError", "ScanRun", "ShopifySyncRun", "Variant",
           "record_audit"]
