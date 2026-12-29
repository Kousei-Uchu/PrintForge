"""Configuration loading: YAML file + FORGE__SECTION__KEY environment overrides."""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator

from app.core.exceptions import ConfigError
from app.core.switch_rule import DEFAULT_RULE, VARIABLES, RuleError
from app.core.switch_rule import validate as validate_rule

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = PROJECT_ROOT / "config"


class _Section(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class ApplicationConfig(_Section):
    name: str = "Forge"
    environment: str = "production"
    timezone: str = "Australia/Sydney"
    currency: str = "AUD"


class ServerConfig(_Section):
    host: str = "127.0.0.1"
    port: int = 8765
    lan_access: bool = False


class DatabaseConfig(_Section):
    path: str = "data/forge.db"
    wal_mode: bool = True


class AIConfig(_Section):
    provider: str = "ollama"
    base_url: str = "http://192.168.1.154:11434"
    openai_compatible_url: str = "http://192.168.1.154:11434/v1"
    model: str = "qwen3-coder:30b"   # default; the UI model picker stores the active choice in the database
    temperature: float = 0.2
    keep_alive: str = "10m"
    timeout: int = Field(180, validation_alias=AliasChoices("timeout", "request_timeout"))
    max_tool_iterations: int = 20
    # Ollama's default context window can be small; the tool schemas alone need several thousand tokens.
    # None = let the server decide (not recommended with the full tool set).
    num_ctx: int | None = 16384


class FilesystemConfig(_Section):
    scan_drives: bool = True
    scan_roots: list[str] = Field(default_factory=list)
    scan_archives: bool = True
    max_archive_depth: int = 5
    hash_algorithm: Literal["sha256"] = "sha256"
    hash_workers: int | None = Field(None, ge=1, le=16, description="files hashed at once during a scan; empty = chosen from the CPU cores and free memory (at most 4); 1 = one at a time (best for a spinning disk)")
    incremental_scan: bool = True
    excluded_directories: list[str] = Field(default_factory=list)
    allowed_write_roots: list[str] = Field(default_factory=list)

    archive_max_entries: int = 100_000
    archive_max_total_uncompressed_bytes: int = 20 * 1024**3
    archive_max_entry_bytes: int = 4 * 1024**3
    archive_max_compression_ratio: int = 1000
    archive_max_nested_bytes: int = 1024**3

    metadata_max_archive_entry_bytes: int = 256 * 1024**2
    metadata_max_topology_triangles: int = 2_000_000
    metadata_max_components_triangles: int = 300_000

    hash_chunk_bytes: int = 1024**2
    db_batch_size: int = 200


class SlicerConfig(_Section):
    enabled: bool = True
    executable: str | None = None
    default: bool = False


class BlenderConfig(_Section):
    """Blender builds the render scene (0.31.0, D62). Forge finds and probes the executable and runs one script of its own on it (build_scene.py); that script was tried in Blender 5.0.1 only."""
    enabled: bool = True
    executable: str | None = None


class SlicersConfig(_Section):
    orcaslicer: SlicerConfig = Field(default_factory=lambda: SlicerConfig(default=True))
    bambu_studio: SlicerConfig = Field(default_factory=SlicerConfig)
    # Path to the owner's saved Orca Master Filament Preset (a user preset .json). Config-only like the executables: it decides what Forge reads.
    orca_master_filament_preset: str | None = None


class SlicingConfig(_Section):
    """Which slicer slices what, and when to switch (0.49.0, D80-D82). Editable in Settings."""
    engine: Literal["auto", "bambu_studio", "orcaslicer"] = Field("auto", description="auto = decide per file; or force one slicer for every slice")
    unknown_origin_first: Literal["bambu_studio", "orcaslicer"] = Field("bambu_studio", description="the slicer tried first when the 3MF does not say which app saved it")
    fallback_to_other_engine: bool = Field(True, description="when the first slicer fails, try the other one (only in auto mode)")
    use_switch_rule: bool = Field(True, description="after a Bambu Studio slice, redo it in OrcaSlicer when the switch rule is true")
    switch_rule: str = Field(DEFAULT_RULE, description="true = redo the slice in OrcaSlicer. Names: " + ", ".join(VARIABLES))
    project_folder: str = Field("", description="where combined project 3MFs are saved; empty = the projects folder inside Forge's data folder")
    per_plate: bool = Field(True, description="slice plate by plate so one bad plate does not stop the others")
    use_original_3mf: bool = Field(True, description="slice a copy of the product's own 3MF (its process preset, plates and settings) instead of a rebuilt plate")
    orca_auto_value_fixes: dict[str, str] = Field(default_factory=lambda: {"raft_first_layer_expansion": "2", "tree_support_wall_count": "0"},
                                                  description="Bambu Studio's -1 (auto) values that OrcaSlicer refuses, and what to use instead in the copy sent to Orca")

    @field_validator("switch_rule")
    @classmethod
    def _rule_ok(cls, v: str) -> str:
        try:
            return validate_rule(v)
        except RuleError as exc:
            raise ValueError(str(exc)) from exc


class RenderConfig(_Section):
    """Product renders made with Blender Cycles (0.32.0, D63)."""
    width: int = Field(1600, ge=64, le=8192)
    height: int = Field(1600, ge=64, le=8192)
    samples: int = Field(128, ge=1, le=4096, description="Cycles samples per pixel; the denoiser cleans up what is left")
    denoise: bool = True
    use_gpu: bool = Field(False, description="try Blender's GPU rendering (OptiX, CUDA, HIP, Metal); falls back to the CPU if none works")
    timeout_minutes: int = Field(60, ge=1, le=1440, description="one render run is stopped after this long")


class JobsConfig(_Section):
    max_concurrent_slices: int = 1
    retry_limit: int = 3
    retry_backoff_seconds: int = 10
    slice_timeout_seconds: int = 1800
    probe_timeout_seconds: int = 15
    worker_threads: int = 2             # job-engine workers (slicer processes are limited separately)
    poll_interval_seconds: float = 0.5
    yield_poll_seconds: float = 2.0     # how long a job waiting on a slicer/scan/child is parked between checks
    max_backoff_seconds: int = 900


class ShopifyConfig(_Section):
    enabled: bool = False
    shop: str | None = None            # "my-store" or "my-store.myshopify.com"; SHOPIFY_SHOP env also works
    api_version: str = "2026-10"       # pinned deliberately; never "latest"
    write_back_enabled: bool = False
    page_size: int = 10                # products per page (variants are nested; query cost is capped at 1000)
    variants_page_size: int = 50
    request_timeout: int = 60
    max_retries: int = 5
    incremental_overlap_seconds: int = 120
    # Write-back (spec 7.5). write_back_enabled is the operator's switch and is OFF by default; even when on, nothing is
    # written until a person also approves it in the UI, and every run needs its own approval of a reviewed plan.
    writeback_plan_ttl_hours: int = 24     # an unapplied plan older than this must be re-planned (the data may have changed)


class MatchingWeights(_Section):
    """Initial defaults from spec 8.3. Not calibrated probabilities; tune against real data."""
    exact_sku: float = 40
    product_identifier: float = 35
    filename_similarity: float = 25
    folder_similarity: float = 15
    tag_similarity: float = 10
    description_similarity: float = 10
    # Visual matching (DECISIONS D28). The spec's ai_semantic default was 10, too little for a file whose name says nothing:
    # a vision-model "same object" verdict is the only signal such a file can earn, so the default is raised to 40. These
    # signals never auto-confirm (auto-confirm still needs an SKU / product-id hit) and add 0 until the evidence exists.
    ai_semantic: float = 40
    image_caption: float = 25       # vision-model caption of the rendered model vs the product's title/tags/image caption
    weight_consistency: float = 8   # corroborating only: counts when other signals already reach weight_min_other_points
    # Deviation from the spec table (see DECISIONS D16): extra points when the normalised filename equals
    # the normalised product title, because pipeline step 4 names exact title match as its own signal.
    exact_title_bonus: float = 25


class VisionConfig(_Section):
    """Image-based matching (needs an Ollama model that accepts images; qwen3-coder cannot). Off until a model is named."""
    enabled: bool = False
    model: str | None = None                  # e.g. a vision-capable model installed in Ollama; null = not configured
    thumbnail_px: int = Field(384, ge=128, le=1024)
    render_max_triangles: int = Field(400_000, ge=10_000)
    render_max_file_bytes: int = Field(300 * 1024 * 1024, ge=1_000_000)
    image_allowed_hosts: list[str] = Field(default_factory=lambda: ["cdn.shopify.com"])
    image_max_bytes: int = Field(8 * 1024 * 1024, ge=100_000)
    shortlist_size: int = Field(6, ge=1, le=20)           # candidates per product that get a pairwise image comparison
    run_asset_limit: int = Field(300, ge=1)               # assets captioned per job run (resumable; cached by file hash)
    max_consecutive_failures: int = Field(5, ge=1)
    request_timeout: int = Field(240, ge=10)


class MatchingConfig(_Section):
    weights: MatchingWeights = Field(default_factory=MatchingWeights)
    vision: VisionConfig = Field(default_factory=VisionConfig)
    # Weight consistency (Shopify variant weight vs slicer-reported filament grams, else a volume-based plausibility range)
    weight_min_other_points: float = 15       # the weight signal only counts when the other signals already total this
    weight_tolerance: float = 0.35            # |product - sliced| / sliced within this = full points (packaging, rounding)
    weight_assumed_density_g_cm3: float = 1.24  # used only for the volume-based range
    weight_infill_min_fraction: float = 0.12  # printed mass is assumed to fall between this and 1.0 of the solid mass
    assume_mesh_units: str | None = None      # "mm" to let STL/OBJ volumes feed the weight range; null = never (units unknown)
    high_threshold: float = 90
    review_threshold: float = 70
    low_threshold: float = 40
    categories: list[str] = Field(default_factory=lambda: ["mesh", "cad"])
    max_suggestions_per_product: int = 5
    similarity_floor: float = 0.3
    max_posting_list: int = 5000
    extra_ignore_tokens: list[str] = Field(default_factory=list)
    # "Eligible for automatic matching" (score >= high) is only acted on when this is true AND the
    # candidate has an SKU / product-identifier hit AND beats the runner-up by the margin below.
    auto_confirm_enabled: bool = False
    auto_confirm_margin: float = 10


class PowerEntry(_Section):
    """One row of the printer power table. Average = typical draw while printing; maximum = the printer's maximum input power."""

    key: str
    label: str
    group: Literal["bambu", "orca"]       # which slicer's jobs this printer's numbers apply to
    average_w: float | None = Field(None, ge=0)
    max_w: float | None = Field(None, ge=0)
    source: str = ""


# Seeded 2026-11-29. Bambu: wiki.bambulab.com/en/general/power-consumption (max at 220 V; "Avg PLA" from Bambu's own dynamic tests).
# Snapmaker U1: snapmaker.com/en/snapmaker-u1/specs publishes max input power only; it publishes no average, so the average below is
# YOUR cost default (200 W), not a measurement. Edit any value in Settings.
DEFAULT_POWER_TABLE = [
    {"key": "bambu_a1", "label": "Bambu Lab A1", "group": "bambu", "average_w": 95, "max_w": 1300,
     "source": "Bambu wiki: avg PLA 95 W; max 1300 W at 220 V"},
    {"key": "bambu_p1s", "label": "Bambu Lab P1S", "group": "bambu", "average_w": 105, "max_w": 1100,
     "source": "Bambu wiki: avg PLA 105 W; max 1100 W at 220 V"},
    {"key": "bambu_x1c", "label": "Bambu Lab X1C", "group": "bambu", "average_w": 105, "max_w": 1100,
     "source": "Bambu wiki: avg PLA 105 W; max 1100 W at 220 V"},
    {"key": "snapmaker_u1", "label": "Snapmaker U1", "group": "orca", "average_w": 200, "max_w": 1150,
     "source": "Snapmaker spec: max input 1150 W (220-240 V). No average is published: 200 W is the owner's default, not a measurement"},
]


class ProductionConfig(_Section):
    """Business inputs for cost calculation. None means "not configured": the component is left out and reported,
    never silently treated as zero (spec 10.3). Percentages are fractions (0.05 = 5%).

    Values that have a default (electricity, margins, consumables, fallback spool) are the owner's stated starting values.
    Every cost record says when a default stood in for a missing value."""

    currency: str = "AUD"
    electricity_tariff_per_kwh: float | None = 0.035
    default_machine_cost_per_hour: float | None = None  # used only when the printer has no purchase price/lifetime
    default_power_w: float | None = None  # last resort when neither the printer nor the power table gives a value
    # Power: the table gives an average and a maximum per printer; the slider picks a point between them (or a hard watt value).
    power_table: list[PowerEntry] = Field(default_factory=lambda: [PowerEntry(**e) for e in DEFAULT_POWER_TABLE])
    power_mode: Literal["watts", "percent"] = "watts"
    power_hard_w: float = Field(200.0, ge=0)             # used when power_mode == "watts" (kept between average and maximum)
    power_percent: float = Field(0.08, ge=0, le=1)       # used when power_mode == "percent": 0 = average, 1 = maximum
    energy_error_margin: float = Field(0.25, ge=0, le=5)    # added to the electricity cost
    filament_error_margin: float = Field(0.25, ge=0, le=5)  # added to the filament cost (waste, purge, failed starts)
    labour_rate_per_hour: float | None = None
    labour_minutes_per_print: float | None = None  # include support removal and post-processing time here
    consumables_per_hour: float | None = 0.15
    consumables_per_print: float | None = None
    packaging_per_unit: float | None = None
    waste_allowance_fraction: float | None = None  # legacy: when set it replaces filament_error_margin
    failed_print_allowance_fraction: float | None = None  # of filament + electricity + machine cost
    fallback_spool_price: float | None = 30.0      # used when a filament entry has no spool price (or a slot has no filament)
    fallback_spool_weight_g: float | None = Field(1000.0, gt=0)
    # Set true once you have compared Forge's time/filament numbers with the slicer's own window (DECISIONS D18).
    slicer_mapping_confirmed: bool = False


class AgentConfig(_Section):
    """Agent behaviour and approval policy (spec 13, 17.4).

    permissions maps a tool name to "automatic" | "approval" | "disabled". A tool can never be set *below* its built-in
    minimum (for example file organisation always needs approval) and tools that Forge does not implement
    (printer jobs, deleting originals) cannot be enabled here at all. Shopify metafield writes are always approval-level and
    also need shopify.write_back_enabled plus a person's approval in the UI.
    """

    enabled: bool = True
    permissions: dict[str, Literal["automatic", "approval", "disabled"]] = Field(default_factory=dict)
    bulk_approval_threshold: int = 5       # bulk jobs touching more items than this need approval first
    history_messages: int = 40             # conversational context sent to the model (not authoritative state)
    max_tool_result_chars: int = 8000      # tool results are truncated before the model sees them
    max_consecutive_tool_errors: int = 5
    max_repeated_calls: int = 3            # the same tool+arguments more than this many times = loop
    probe_ttl_hours: int = 24              # a passed tool-calling probe is trusted this long
    require_tool_calling_probe: bool = True
    mcp_allow_writes: bool = False         # MCP clients (POST /mcp, scripts/forge_mcp.py) may run tools that need approval in Forge's own page (organise files, confirm/reject matches); Shopify write-back is never offered


class ExportConfig(_Section):
    """Where Forge writes files meant for you or another tool to pick up (fix proposals, reports). Editable in Settings."""
    share_dir: str = "~/Shared/forge-share"


class AutopilotConfig(_Section):
    """The one-click pipeline (0.47.0, app/services/autopilot.py). Every decision it makes for you is reversible and listed in its report."""
    steps: list[str] = Field(default_factory=lambda: ["presets", "scan", "analyse", "shopify", "match", "models", "slice", "render"])
    auto_confirm_score: float = 90          # confirm a file<->product match by itself at or above this score ...
    auto_confirm_margin: float = 10         # ... and only when it beats the runner-up by this many points
    max_objects_auto: int = 12              # a file with more objects than this is left for you to pick from
    max_products: int = 0                   # 0 = every product
    toast: bool = True                      # a Windows notification when the run ends (unverified on a real PC)
    webhook_url: str | None = None          # phone/chat notification, e.g. https://ntfy.sh/your-secret-topic
    webhook_kind: Literal["ntfy", "discord", "slack", "json"] = "ntfy"


class WebSearchConfig(_Section):
    """Web search for the spool scan (D56). Forge only searches and reads pages when a spool photo is scanned, and every value taken from a page
    must be quoted from that page. `provider`: "duckduckgo" (scrapes DuckDuckGo's HTML page: no key, fragile, may be rate limited) or
    "searxng" (your own SearXNG server, needs `searxng_url`; its JSON output must be switched on)."""
    enabled: bool = True
    provider: Literal["duckduckgo", "searxng"] = "duckduckgo"
    searxng_url: str | None = None
    max_results: int = Field(6, ge=1, le=20)
    max_pages: int = Field(3, ge=0, le=6)
    page_max_chars: int = Field(20_000, ge=2_000, le=100_000)
    page_max_bytes: int = Field(1_500_000, ge=50_000, le=10_000_000)
    timeout: int = Field(15, ge=3, le=120)


class SpoolScanConfig(_Section):
    """Reading a photo of the side of a spool (D56). Uses `matching.vision.model` unless `vision_model` is set (needs a model that accepts images)."""
    enabled: bool = True
    vision_model: str | None = None
    max_images: int = Field(3, ge=1, le=6)
    max_image_bytes: int = Field(8 * 1024 * 1024, ge=100_000)
    request_timeout: int = Field(240, ge=10)
    web_search: WebSearchConfig = Field(default_factory=WebSearchConfig)


class CatalogueSourceConfig(_Section):
    """One store Forge can suggest from (D73). `kind` bambu = Bambu Lab's store API; shopify = any store that serves `<base_url>/products.json`.
    `colour_from`: where a colour's hex comes from: swatch (the colour's swatch picture), image_text (a hex code printed inside the variant's
    picture, read by the vision model), or none."""
    name: str = Field(pattern=r"^[a-z0-9_-]{1,40}$")
    kind: Literal["bambu", "shopify"]
    label: str | None = None
    base_url: str = Field(pattern=r"^https?://")
    api_base: str | None = Field(None, pattern=r"^https?://", description="bambu only; empty = Bambu's store API")
    currency: str = Field("AUD", pattern=r"^[A-Za-z]{3}$")
    region: str = "AU"
    colour_from: Literal["swatch", "image_text", "none"] = "none"
    default_diameter_mm: float | None = Field(None, gt=0, le=5)
    enabled: bool = True


def _default_catalogue_sources() -> list[CatalogueSourceConfig]:
    return [CatalogueSourceConfig(name="bambu", kind="bambu", label="Bambu Lab AU", base_url="https://au.store.bambulab.com", colour_from="swatch",
                                  default_diameter_mm=1.75),
            CatalogueSourceConfig(name="siddament", kind="shopify", label="Siddament", base_url="https://siddament.com.au", colour_from="image_text")]


class CatalogueConfig(_Section):
    """Store catalogues (D73): suggestions when you add a filament, part or consumable. Forge only reads public product listings, only when you
    press Refresh (or `auto_refresh` is on and the copy is older than `ttl_hours`), and every suggestion is a draft you review before saving."""
    enabled: bool = True
    ttl_hours: float = Field(24.0, gt=0, le=24 * 30)
    request_delay: float = Field(1.0, ge=0, le=30, description="seconds between requests to a store")
    auto_refresh: bool = Field(False, description="start a background refresh when a search finds the copy older than ttl_hours")
    hex_from_image_text: bool = Field(True, description="allow the vision model to read hex codes printed in variant pictures")
    max_image_bytes: int = Field(5 * 1024 * 1024, ge=100_000, le=50 * 1024 * 1024)
    sources: list[CatalogueSourceConfig] = Field(default_factory=_default_catalogue_sources)


class LibraryConfig(_Section):
    """Library clean-up (D59): classifying files, reading what is inside them, grouping projects."""
    analyse_workers: int | None = Field(None, ge=1, le=32, description="files read in parallel; empty = chosen from the CPU cores (at most 8)")
    sniff_bytes: int = Field(65536, ge=4096, le=4_000_000, description="how much of a G-code file is read to tell a macro from a sliced toolpath")
    max_light_3mf_bytes: int = Field(3 * 1024**3, ge=1_000_000, description="3MF files larger than this are classified by name only")
    batch_size: int = Field(200, ge=10, le=2000)


class PerformanceConfig(_Section):
    """Limits on how much Forge runs at once (D61). Empty = chosen from this PC's CPU cores and free memory."""
    max_workers: int | None = Field(None, ge=1, le=32, description="no kind of parallel work uses more than this many threads")
    reserve_memory_mb: int = Field(1024, ge=0, le=65536, description="memory left alone when working out how many workers fit")


class AppConfig(_Section):
    application: ApplicationConfig = Field(default_factory=ApplicationConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    ai: AIConfig = Field(default_factory=AIConfig)
    filesystem: FilesystemConfig = Field(default_factory=FilesystemConfig)
    slicers: SlicersConfig = Field(default_factory=SlicersConfig)
    slicing: SlicingConfig = Field(default_factory=SlicingConfig)
    blender: BlenderConfig = Field(default_factory=BlenderConfig)
    render: RenderConfig = Field(default_factory=RenderConfig)
    jobs: JobsConfig = Field(default_factory=JobsConfig)
    shopify: ShopifyConfig = Field(default_factory=ShopifyConfig)
    matching: MatchingConfig = Field(default_factory=MatchingConfig)
    production: ProductionConfig = Field(default_factory=ProductionConfig)
    agent: AgentConfig = Field(default_factory=AgentConfig)
    autopilot: AutopilotConfig = Field(default_factory=AutopilotConfig)
    export: ExportConfig = Field(default_factory=ExportConfig)
    spool_scan: SpoolScanConfig = Field(default_factory=SpoolScanConfig)
    catalogue: CatalogueConfig = Field(default_factory=CatalogueConfig)
    library: LibraryConfig = Field(default_factory=LibraryConfig)
    performance: PerformanceConfig = Field(default_factory=PerformanceConfig)

    # Not part of the YAML: where the config came from, and the project root used for relative paths.
    source_path: str | None = Field(default=None, exclude=True)

    def resolve_path(self, value: str | Path) -> Path:
        p = Path(value)
        return p if p.is_absolute() else (PROJECT_ROOT / p)

    @property
    def db_path(self) -> Path:
        return self.resolve_path(self.database.path)

    @property
    def data_dir(self) -> Path:
        return self.db_path.parent

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"


def _apply_env_overrides(raw: dict[str, Any], environ: dict[str, str]) -> dict[str, Any]:
    """FORGE__AI__BASE_URL=... -> raw['ai']['base_url']. Values are parsed as YAML scalars."""
    out = copy.deepcopy(raw)
    for key, value in environ.items():
        if not key.startswith("FORGE__"):
            continue
        parts = [p.lower() for p in key.split("__")[1:] if p]
        if not parts:
            continue
        node = out
        for part in parts[:-1]:
            node = node.setdefault(part, {})
            if not isinstance(node, dict):
                raise ConfigError(f"Environment override {key} conflicts with a non-section value")
        try:
            node[parts[-1]] = yaml.safe_load(value)
        except yaml.YAMLError as exc:
            raise ConfigError(f"Environment override {key} is not valid YAML: {exc}") from exc
    return out


def find_config_file(explicit: str | Path | None = None) -> Path | None:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    elif os.environ.get("FORGE_CONFIG"):
        candidates.append(Path(os.environ["FORGE_CONFIG"]))
    else:
        candidates += [CONFIG_DIR / "config.yaml", CONFIG_DIR / "config.example.yaml"]
    for c in candidates:
        if c.is_file():
            return c
    if explicit or os.environ.get("FORGE_CONFIG"):
        raise ConfigError(f"Configuration file not found: {candidates[0]}")
    return None


def load_dotenv(path: Path | None = None) -> None:
    """Load KEY=VALUE lines from .env into os.environ (existing variables win). No dependency needed."""
    f = path or (PROJECT_ROOT / ".env")
    if not f.is_file():
        return
    for line in f.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip("'\""))


def load_config(path: str | Path | None = None, environ: dict[str, str] | None = None) -> AppConfig:
    if environ is None and path is None:
        load_dotenv()
    cfg_file = find_config_file(path)
    raw: dict[str, Any] = {}
    if cfg_file is not None:
        try:
            raw = yaml.safe_load(cfg_file.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            raise ConfigError(f"Invalid YAML in {cfg_file}: {exc}") from exc
        if not isinstance(raw, dict):
            raise ConfigError(f"{cfg_file} must contain a mapping at the top level")
    raw = _apply_env_overrides(raw, dict(os.environ if environ is None else environ))
    try:
        cfg = AppConfig.model_validate(raw)
    except Exception as exc:  # pydantic.ValidationError
        raise ConfigError(f"Invalid configuration: {exc}") from exc
    cfg.source_path = str(cfg_file) if cfg_file else None
    return cfg
