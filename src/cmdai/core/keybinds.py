"""Configurable keybinds registry, normalization, and collision guards."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple


KEYBIND_SPECS: List[Dict[str, Any]] = [
    {
        "id": "command_palette",
        "default": "ctrl+p",
        "action": "command_palette",
        "label": "Command Palette",
        "desc": "Open command & shortcut palette modal (/help)",
        "show": False,
    },
    {
        "id": "cycle_mode",
        "default": "shift+tab",
        "action": "cycle_mode",
        "label": "Cycle Agent Mode",
        "desc": "Switch agent mode between auto, plan, and code",
        "show": True,
    },
    {
        "id": "cycle_thinking",
        "default": "ctrl+t",
        "action": "cycle_thinking",
        "label": "Cycle Thinking Level",
        "desc": "Cycle reasoning effort (low / medium / high / max)",
        "show": True,
    },
    {
        "id": "send_to_background",
        "default": "ctrl+b",
        "action": "send_to_background",
        "label": "Send to Background",
        "desc": "Detach active shell command into a background task",
        "show": False,
    },
    {
        "id": "open_background_tasks",
        "default": "alt+b",
        "action": "open_background_tasks",
        "label": "Background Tasks",
        "desc": "Open background tasks & subagents manager (/bg)",
        "show": False,
    },
    {
        "id": "voice_dictation",
        "default": "f2",
        "action": "toggle_voice_dictation",
        "label": "Voice Dictation",
        "desc": "Start or stop Whisper voice dictation",
        "show": False,
    },
    {
        "id": "toggle_tools",
        "default": "alt+t",
        "action": "toggle_tools",
        "label": "Toggle Tools",
        "desc": "Expand or collapse tool blocks in chat",
        "show": False,
    },
    {
        "id": "model_picker",
        "default": "f4",
        "action": "open_models",
        "label": "Model Picker",
        "desc": "Open model & provider selector (/models)",
        "show": False,
    },
    {
        "id": "sessions_picker",
        "default": "f3",
        "action": "open_sessions",
        "label": "Sessions History",
        "desc": "Browse, switch, or delete saved sessions (/sessions)",
        "show": False,
    },
    {
        "id": "new_session",
        "default": "ctrl+n",
        "action": "new_session",
        "label": "New Session",
        "desc": "Start a fresh conversation (/new)",
        "show": False,
    },
    {
        "id": "edit_queued_prompt",
        "default": "alt+up",
        "action": "edit_queued_prompt",
        "label": "Edit Queued Prompt",
        "desc": "Pull the next queued prompt back into the input box",
        "show": False,
    },
    {
        "id": "open_settings",
        "default": "f10",
        "action": "open_settings",
        "label": "Application Settings",
        "desc": "Open fullscreen settings modal (/settings)",
        "show": False,
    },
    {
        "id": "open_usage",
        "default": "f8",
        "action": "open_usage",
        "label": "Usage Analytics",
        "desc": "Open token usage & activity heatmap (/usage)",
        "show": False,
    },
]

DEFAULT_KEYBINDS: Dict[str, str] = {spec["id"]: spec["default"] for spec in KEYBIND_SPECS}
KEYBIND_SPEC_MAP: Dict[str, Dict[str, Any]] = {spec["id"]: spec for spec in KEYBIND_SPECS}

BLOCKED_KEYS = {
    "escape",
    "ctrl+c",
    "ctrl+m",
    "ctrl+i",
    "ctrl+h",
    "ctrl+j",
    "enter",
    "return",
    "tab",
    "backspace",
    "space",
}

TERMINAL_COLLISION_WARNINGS: Dict[str, str] = {
    "ctrl+shift+t": "Windows Terminal uses Ctrl+Shift+T to open a new tab.",
    "ctrl+shift+w": "Windows Terminal / VS Code uses Ctrl+Shift+W to close a tab or pane.",
    "ctrl+shift+n": "Windows Terminal / VS Code uses Ctrl+Shift+N to open a new window.",
    "ctrl+comma": "Windows Terminal / VS Code uses Ctrl+, for host Settings.",
    "ctrl+v": "Windows Terminal / TUI uses Ctrl+V for clipboard paste.",
    "ctrl+shift+c": "Windows Terminal uses Ctrl+Shift+C to copy selection.",
    "ctrl+shift+v": "Windows Terminal uses Ctrl+Shift+V to paste text.",
    "ctrl+shift+p": "Windows Terminal / VS Code uses Ctrl+Shift+P for its Command Palette.",
    "ctrl+grave_accent": "VS Code uses Ctrl+` to toggle its integrated terminal.",
}

_KEY_ALIASES: Dict[str, str] = {
    "backtab": "shift+tab",
    "return": "enter",
    "esc": "escape",
    "ctrl+comma": "ctrl+comma",
    "ctrl+,": "ctrl+comma",
    "ctrl+`": "ctrl+grave_accent",
    "off": "none",
    "disabled": "none",
    "": "none",
}

_PRETTY_TOKENS: Dict[str, str] = {
    "ctrl": "Ctrl",
    "alt": "Alt",
    "shift": "Shift",
    "tab": "Tab",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "escape": "Esc",
    "grave_accent": "`",
    "comma": ",",
    "pageup": "PgUp",
    "pagedown": "PgDn",
}


def normalize_key_name(key: str) -> str:
    """Normalize a Textual key string into canonical lowercase form or 'none'."""
    raw = str(key or "").strip().lower().replace(" ", "")
    if raw in _KEY_ALIASES:
        return _KEY_ALIASES[raw]
    if raw == "none":
        return "none"
    parts = [p for p in raw.split("+") if p]
    if not parts:
        return "none"
    mods = []
    for mod in ("ctrl", "alt", "shift"):
        if mod in parts[:-1]:
            mods.append(mod)
    base = parts[-1]
    if base == ",":
        base = "comma"
    elif base == "`":
        base = "grave_accent"
    return "+".join(mods + [base])


def format_key_display(key: str) -> str:
    """Render a normalized keybind nicely for UI display (e.g. 'ctrl+p' -> 'Ctrl+P')."""
    norm = normalize_key_name(key)
    if norm == "none":
        return "none"
    tokens = []
    for part in norm.split("+"):
        if part in _PRETTY_TOKENS:
            tokens.append(_PRETTY_TOKENS[part])
        elif part.startswith("f") and part[1:].isdigit():
            tokens.append(part.upper())
        elif len(part) == 1:
            tokens.append(part.upper())
        else:
            tokens.append(part.capitalize())
    return "+".join(tokens)


def is_single_plain_printable_key(norm_key: str) -> bool:
    """True when norm_key is a bare single character without Ctrl/Alt/Fn modifiers."""
    if norm_key == "none" or "+" in norm_key:
        return False
    if norm_key.startswith("f") and norm_key[1:].isdigit():
        return False
    return len(norm_key) == 1


def get_effective_keybinds(settings: Any) -> Dict[str, str]:
    """Return all configured keybinds merged over DEFAULT_KEYBINDS."""
    cfg = getattr(settings, "config", None) or {}
    stored = cfg.get("keybinds") if isinstance(cfg, dict) else None
    result: Dict[str, str] = {}
    for spec in KEYBIND_SPECS:
        kb_id = spec["id"]
        if isinstance(stored, dict) and kb_id in stored:
            result[kb_id] = normalize_key_name(str(stored.get(kb_id) or "none"))
        else:
            result[kb_id] = spec["default"]
    return result


def set_keybind(settings: Any, kb_id: str, new_key: str, save: bool = True) -> Tuple[bool, str]:
    """Validate and assign a keybind, clearing duplicates on other actions.

    Returns (accepted, message). Rejected keys (system control keys or bare letters)
    leave config untouched and return (False, reason). Accepted terminal-collision
    keys save successfully and return (True, warning).
    """
    if kb_id not in KEYBIND_SPEC_MAP:
        return False, f"Unknown keybind '{kb_id}'."
    norm = normalize_key_name(new_key)
    if norm != "none":
        if norm in BLOCKED_KEYS:
            return False, f"Key '{format_key_display(norm)}' is reserved by system/terminal input."
        if is_single_plain_printable_key(norm):
            return False, "Plain letters/digits cannot be bound globally; add Ctrl, Alt, or use F1-F12."

    kb_map = settings.config.setdefault("keybinds", {})
    if not isinstance(kb_map, dict):
        kb_map = {}
        settings.config["keybinds"] = kb_map

    for spec in KEYBIND_SPECS:
        if kb_map.get(spec["id"]) is None:
            kb_map[spec["id"]] = spec["default"]

    reassigned_from: Optional[str] = None
    if norm != "none":
        for spec in KEYBIND_SPECS:
            other_id = spec["id"]
            if other_id == kb_id:
                continue
            if normalize_key_name(str(kb_map.get(other_id, spec["default"]))) == norm:
                kb_map[other_id] = "none"
                reassigned_from = spec["label"]

    kb_map[kb_id] = norm
    if save:
        settings.save_config()

    msgs: List[str] = []
    if norm in TERMINAL_COLLISION_WARNINGS:
        msgs.append(f"Warning: {TERMINAL_COLLISION_WARNINGS[norm]}")
    if reassigned_from:
        msgs.append(f"Moved from '{reassigned_from}' (now none).")
    return True, " ".join(msgs)


def reset_keybind(settings: Any, kb_id: str, save: bool = True) -> Tuple[bool, str]:
    """Reset one keybind back to its default key (clearing duplicates if needed)."""
    spec = KEYBIND_SPEC_MAP.get(kb_id)
    if not spec:
        return False, f"Unknown keybind '{kb_id}'."
    return set_keybind(settings, kb_id, spec["default"], save=save)


def reset_all_keybinds(settings: Any, save: bool = True) -> None:
    """Restore every keybind in config to DEFAULT_KEYBINDS."""
    settings.config["keybinds"] = dict(DEFAULT_KEYBINDS)
    if save:
        settings.save_config()
