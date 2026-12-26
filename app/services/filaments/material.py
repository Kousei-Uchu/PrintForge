"""Filament -> Blender material recipe (Phase 10, milestone 1).

The recipe is a plain dict of Principled BSDF inputs. It is generated deterministically from the filament's properties, saved on
the filament (material_json) when the owner saves it, and drawn by the editor preview from the same numbers, so the preview and
the saved material cannot drift apart. A later milestone turns the saved recipe into a real Blender material.

Honesty notes (also shown in the editor):
* The numbers are a *heuristic approximation* of how a printed part looks, not a measurement of the filament.
* Roughness, reflectivity and transmission distance (TD) are only as good as their origin. Each property carries an origin
  ("claimed" by the maker, "measured" by you, "estimated" by eye); values Forge fills in from the finish are marked "preset".
* Input names follow Blender 4.x's Principled BSDF. They have not been run against Blender 5.3 in this build.
"""
from __future__ import annotations

import math
import re
from typing import Any

MATERIAL_RECIPE_VERSION = 1
FINISHES = ("matte", "satin", "glossy", "silk", "metallic", "translucent")
ORIGINS = ("claimed", "measured", "estimated")
PROPERTIES = ("colour_hex", "density_g_cm3", "transmission_distance_mm", "reflectivity", "roughness", "finish")

# What each finish means before the owner's own roughness / reflectivity values are applied.
FINISH_PRESETS: dict[str, dict[str, float]] = {
    "matte": {"roughness": 0.65, "reflectivity": 0.30, "metallic": 0.0, "coat": 0.0, "coat_roughness": 0.3, "anisotropic": 0.0, "transmission_floor": 0.0},
    "satin": {"roughness": 0.45, "reflectivity": 0.40, "metallic": 0.0, "coat": 0.0, "coat_roughness": 0.3, "anisotropic": 0.0, "transmission_floor": 0.0},
    "glossy": {"roughness": 0.25, "reflectivity": 0.50, "metallic": 0.0, "coat": 0.3, "coat_roughness": 0.15, "anisotropic": 0.0, "transmission_floor": 0.0},
    "silk": {"roughness": 0.30, "reflectivity": 0.60, "metallic": 0.0, "coat": 0.5, "coat_roughness": 0.10, "anisotropic": 0.4, "transmission_floor": 0.0},
    "metallic": {"roughness": 0.35, "reflectivity": 0.60, "metallic": 0.7, "coat": 0.0, "coat_roughness": 0.3, "anisotropic": 0.2, "transmission_floor": 0.0},
    "translucent": {"roughness": 0.30, "reflectivity": 0.50, "metallic": 0.0, "coat": 0.1, "coat_roughness": 0.15, "anisotropic": 0.0, "transmission_floor": 0.6},
}
DEFAULT_FINISH = "matte"
DEFAULT_IOR = 1.45          # typical PLA/PETG; Blender's own default is 1.5
_HEX = re.compile(r"^#?([0-9A-Fa-f]{6})([0-9A-Fa-f]{2})?$")

# Typical density by material, offered as a starting point for the density field (the owner should replace it with the spool's value).
TYPICAL_DENSITY_G_CM3 = {"PLA": 1.24, "PETG": 1.27, "ABS": 1.04, "ASA": 1.07, "TPU": 1.21, "PC": 1.20, "PA": 1.14, "NYLON": 1.14, "PVA": 1.23, "PLA-CF": 1.30, "PETG-CF": 1.30}


def typical_density(material_type: str | None) -> float | None:
    return TYPICAL_DENSITY_G_CM3.get((material_type or "").strip().upper())


def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, v))


def srgb_to_linear(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def hex_to_rgb(hex_str: str | None) -> tuple[int, int, int] | None:
    m = _HEX.match(hex_str or "")
    if not m:
        return None
    h = m.group(1)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def generate_material(*, name: str | None = None, colour_hex: str | None = None, finish: str | None = None,
                      roughness: float | None = None, reflectivity: float | None = None,
                      transmission_distance_mm: float | None = None, density_g_cm3: float | None = None,
                      origins: dict[str, str] | None = None) -> dict[str, Any]:
    """Deterministic: the same properties always give the same recipe."""
    origins = origins or {}
    notes: list[str] = []
    rgb = hex_to_rgb(colour_hex)
    if rgb is None:
        rgb = (128, 128, 128)
        notes.append("no valid colour hex: mid grey used")
        colour_src = "preset"
    else:
        colour_src = origins.get("colour_hex", "claimed")
    fin = (finish or "").lower() or None
    if fin is not None and fin not in FINISH_PRESETS:
        notes.append(f"unknown finish '{finish}': {DEFAULT_FINISH} used")
        fin = None
    fin_used = fin or DEFAULT_FINISH
    preset = FINISH_PRESETS[fin_used]
    sources: dict[str, str] = {"colour_hex": colour_src, "finish": origins.get("finish", "claimed") if fin else "preset"}

    def pick(field: str, value: float | None) -> float:
        if value is None:
            sources[field] = "preset"
            return preset[field]
        sources[field] = origins.get(field, "claimed")
        return _clamp(float(value))

    rough = pick("roughness", roughness)
    refl = pick("reflectivity", reflectivity)

    # Transmission distance: the thickness in mm that lets ~10% of light through (Forge's convention, not an industry standard).
    td = None if transmission_distance_mm is None else max(0.0, float(transmission_distance_mm))
    if td is None:
        sources["transmission_distance_mm"] = "preset"
        trans = preset["transmission_floor"]
        if trans:
            notes.append("translucent finish without a transmission distance: a default translucency is used")
    else:
        sources["transmission_distance_mm"] = origins.get("transmission_distance_mm", "claimed")
        trans = max(_clamp((td - 0.2) / 2.8), preset["transmission_floor"])
    absorption = None
    if trans > 0 and td:
        # Beer-Lambert: 10% transmission at TD  ->  density = ln(10) / TD per mm; coloured by the filament colour.
        absorption = round(math.log(10) / td, 4)
    if density_g_cm3 is not None:
        sources["density_g_cm3"] = origins.get("density_g_cm3", "claimed")

    lin = [round(srgb_to_linear(c / 255), 5) for c in rgb]
    recipe = {
        "version": MATERIAL_RECIPE_VERSION,
        "generator": "forge.deterministic.v1",
        "name": name or "Filament",
        "shader": "Principled BSDF",
        "finish": fin_used,
        "inputs": {
            "Base Color": [*lin, 1.0],
            "Metallic": round(preset["metallic"], 4),
            "Roughness": round(rough, 4),
            "IOR": DEFAULT_IOR,
            "Specular IOR Level": round(refl, 4),
            "Transmission Weight": round(trans, 4),
            "Coat Weight": round(preset["coat"], 4),
            "Coat Roughness": round(preset["coat_roughness"], 4),
            "Anisotropic": round(preset["anisotropic"], 4),
        },
        "volume": {"absorption_density_per_mm": absorption, "colour_linear": lin} if absorption else None,
        "display": {"srgb": list(rgb), "hex": "#%02X%02X%02X" % rgb},
        "sources": sources,
        "notes": notes + ["approximation generated from the filament's properties; not a measurement",
                          "input names follow Blender 4.x Principled BSDF; not yet run against Blender 5.3"],
    }
    return recipe


def recipe_for_filament(f: Any) -> dict[str, Any]:
    """Recipe for a Filament row (or anything with the same attributes)."""
    return generate_material(name=getattr(f, "name", None), colour_hex=f.colour_hex, finish=f.finish, roughness=f.roughness,
                             reflectivity=f.reflectivity, transmission_distance_mm=f.transmission_distance_mm,
                             density_g_cm3=f.density_g_cm3, origins=f.property_origins_json or {})
