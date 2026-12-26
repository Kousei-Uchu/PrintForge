"""Which slicer slices a product, and which one is the back-up (0.49.0, DECISIONS D82).

Order of authority, first match wins:
 1. the slicer chosen for THIS job (Assisted page, queue, Autopilot, agent) - anything but "auto";
 2. Settings -> slicing.engine, when it is not "auto" (one slicer for everything);
 3. the slicer the owner pinned on the file (`assets.preferred_slicer`);
 4. the app that saved the 3MF: an Orca / Snapmaker Orca file goes to OrcaSlicer, a Bambu Studio file to Bambu Studio;
 5. a file that does not say: `slicing.unknown_origin_first` (Bambu Studio by default, the owner's rule "try Bambu first").

Choices 1-3 are the owner's word: no back-up slicer and no switch rule are applied. In 4 and 5 the OTHER installed slicer is the back-up
(`slicing.fallback_to_other_engine`): used when the first one fails, and, after a Bambu Studio slice, when the switch rule says so.
A Bambu-first plan whose back-up is not installed simply stays with Bambu.
"""
from __future__ import annotations

from typing import Any

from app.core.config import AppConfig

SLICERS = ("bambu_studio", "orcaslicer")
AUTO = "auto"
_LABEL = {"bambu_studio": "Bambu Studio", "orcaslicer": "OrcaSlicer"}


def other(slicer: str) -> str:
    return "orcaslicer" if slicer == "bambu_studio" else "bambu_studio"


def choose(cfg: AppConfig, installed: set[str], *, requested: str | None, origin_app: str | None, preferred: str | None) -> dict[str, Any]:
    """{"primary", "fallback", "rule_applies", "reason", "owner_choice"}. `primary` is None when no slicer is installed."""
    sc = cfg.slicing
    inst = {s for s in installed if s in SLICERS}
    if not inst:
        return {"primary": None, "fallback": None, "rule_applies": False, "owner_choice": False, "reason": "no slicer is installed or configured"}

    def fixed(name: str, why: str) -> dict[str, Any]:
        if name not in inst:
            alt = sorted(inst)[0]
            return {"primary": alt, "fallback": None, "rule_applies": False, "owner_choice": False,
                    "reason": f"{why}, but {_LABEL[name]} is not installed here; using {_LABEL[alt]}"}
        return {"primary": name, "fallback": None, "rule_applies": False, "owner_choice": True, "reason": why}

    if requested and requested != AUTO:
        if requested not in SLICERS:
            raise ValueError(f"slicer must be one of {', '.join(SLICERS)} or auto")
        return fixed(requested, f"{_LABEL[requested]} chosen for this slice")
    if sc.engine != AUTO:
        return fixed(sc.engine, f"Settings force {_LABEL[sc.engine]} for every slice")
    if preferred in SLICERS:
        return fixed(preferred, f"you pinned {_LABEL[preferred]} for this file")

    if origin_app in SLICERS:
        first, why = origin_app, f"the file was saved by {_LABEL[origin_app]}"
    else:
        first, why = sc.unknown_origin_first, f"the file does not say which app saved it; trying {_LABEL[sc.unknown_origin_first]} first"
    if first not in inst:
        first, why = sorted(inst)[0], why + f" ({_LABEL[first]} is not installed here)"
    back = other(first) if (sc.fallback_to_other_engine and other(first) in inst) else None
    return {"primary": first, "fallback": back, "rule_applies": first == "bambu_studio" and back == "orcaslicer" and sc.use_switch_rule,
            "owner_choice": False, "reason": why}
