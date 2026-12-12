"""Resolve orchestrator preset ids to the real planner/coder models.

The app stores the selected orchestrator as ``provider="orchestrator",
model="orch_<timestamp>"``. That id is useful to the orchestrator itself, but
every other subsystem (context window, summarizer, browser, shots, UI labels)
needs a real provider/model pair. Keeping that mapping in one place avoids the
``Unknown provider: orchestrator`` class of bugs and makes "Orchestrator 1"
show up instead of the raw id.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple


def _get_settings(settings: Any = None) -> Any:
    if settings is not None:
        return settings
    from .settings import get_settings

    return get_settings()


def _named_preset(preset: Dict[str, Any], settings: Any, index: Optional[int] = None) -> Dict[str, Any]:
    """Return a copy of the preset with a non-empty display name."""
    out = dict(preset or {})
    name = str(out.get("name") or "").strip()
    if name:
        out["name"] = name
        return out

    if index is None:
        try:
            presets = settings.get_orchestrator_presets()
        except Exception:
            presets = []
        pid = str(out.get("id") or "")
        index = 0
        for i, cand in enumerate(presets):
            if str(cand.get("id") or "") == pid:
                index = i
                break
    out["name"] = f"Orchestrator {(index or 0) + 1}"
    return out


def find_orchestrator_preset(model_id: str, settings: Any = None) -> Optional[Dict[str, Any]]:
    """Find the preset selected by id or name, then fall back to the first one."""
    s = _get_settings(settings)
    mid = str(model_id or "").strip()

    if mid:
        try:
            preset = s.get_orchestrator_preset(mid)
            if preset:
                return _named_preset(preset, s)
        except Exception:
            pass

    try:
        presets = s.get_orchestrator_presets()
    except Exception:
        presets = []

    if mid:
        for i, preset in enumerate(presets):
            if str(preset.get("id") or "") == mid or str(preset.get("name") or "") == mid:
                return _named_preset(preset, s, i)

    if presets:
        return _named_preset(presets[0], s, 0)
    return None


def resolve_runtime_model(
    provider_id: str,
    model_id: str,
    settings: Any = None,
    prefer: str = "planner",
) -> Tuple[str, str, str]:
    """Map ``orchestrator/orch_...`` to a real provider/model plus its label.

    ``prefer`` chooses which side of the preset to use for a fresh request:
    ``"planner"`` for planning/summarizing at idle, ``"coder"`` for context and
    browser/shots. If the preferred side is missing the other one is used.
    Non-orchestrator inputs are returned unchanged with an empty label.
    """
    prov = str(provider_id or "").strip()
    mod = str(model_id or "").strip()
    is_orchestrator = prov.lower() == "orchestrator" or mod.startswith("orch_")
    if not is_orchestrator:
        return prov, mod, ""

    preset = find_orchestrator_preset(mod, settings)
    if not preset:
        return prov, mod, ""

    label = str(preset.get("name") or "Orchestrator").strip() or "Orchestrator"
    order = ("coder", "planner") if str(prefer or "").lower() == "coder" else ("planner", "coder")
    for key in order:
        side_provider = str(preset.get(f"{key}_provider") or "").strip()
        side_model = str(preset.get(f"{key}_model") or "").strip()
        if side_provider and side_model and side_provider.lower() != "orchestrator":
            return side_provider, side_model, label
    return prov, mod, label


def display_model_label(model_id: str, provider_id: str = "", settings: Any = None) -> str:
    """Human label for a model: the preset name for orchestrators, else the id."""
    _prov, _mod, label = resolve_runtime_model(
        provider_id, model_id, settings, prefer="planner"
    )
    if label:
        return label
    if str(provider_id or "").lower() == "orchestrator" or str(model_id or "").startswith("orch_"):
        return "Orchestrator"
    return str(model_id or "Model")
