"""Fullscreen application settings and configurable keybinds modal."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from ...core.keybinds import (
    KEYBIND_SPECS,
    format_key_display,
    get_effective_keybinds,
    normalize_key_name,
    reset_all_keybinds,
    reset_keybind,
    set_keybind,
)
from ...core.launcher import install_global_launcher
from ...core.settings import get_settings


_SURFACE_COLORS: Dict[str, str] = {
    "pure-black": "#000000",
    "github-dark": "#0d1117",
    "midnight": "#070b12",
    "charcoal": "#111317",
}

_ACCENT_COLORS: Dict[str, str] = {
    "blue": "#58a6ff",
    "cyan": "#39c5cf",
    "emerald": "#3fb950",
    "violet": "#bc8cff",
    "amber": "#d29922",
    "rose": "#f778ba",
}


class _SettingsTabButton(Static):
    """Clickable full-width top navigation tab matching UsageModal."""

    def __init__(self, tab_id: str, label: str, **kwargs):
        super().__init__(label, **kwargs)
        self.tab_id = tab_id

    def on_click(self, event: events.Click) -> None:
        event.stop()
        scr = self.screen
        if isinstance(scr, SettingsModal):
            scr.switch_tab(self.tab_id)


class _PermModeBar(Horizontal):
    """Full-width keyboard- and mouse-controllable mode selector for Tool Permissions."""

    DEFAULT_CSS = """
    _PermModeBar {
        width: 100%;
        height: 1;
        padding: 0;
        margin: 0 0 1 0;
        background: transparent;
    }
    _PermModeBar.is-selected {
        background: #1c2430;
    }
    """

    def render_state(
        self,
        is_selected: bool,
        active_mode: str,
        accent_hex: str = "#58a6ff",
        surface_hex: str = "#000000",
    ) -> None:
        self.set_class(is_selected, "is-selected")
        try:
            self.styles.background = "#1c2430" if is_selected else surface_hex
        except Exception:
            pass
        for btn in self.children:
            if not isinstance(btn, _PermModeBtn):
                continue
            pm = btn.mode_id
            try:
                is_act = pm == active_mode
                btn.set_class(is_act, "is-active")
                if is_act:
                    btn.styles.color = "#ffffff" if is_selected else accent_hex
                    btn.styles.background = "#263244" if is_selected else "#1c2430"
                else:
                    btn.styles.color = "#c9d1d9" if is_selected else "#8b949e"
                    btn.styles.background = "#1c2430" if is_selected else "#0d1117"
            except Exception:
                pass


class _PermModeBtn(Static):
    """Clickable full-width equal tab button (auto / plan / code) for Tool Permissions."""

    def __init__(self, mode_id: str, label: str, **kwargs):
        super().__init__(label, **kwargs)
        self.mode_id = mode_id

    def on_click(self, event: events.Click) -> None:
        event.stop()
        scr = self.screen
        if isinstance(scr, SettingsModal):
            scr.set_perm_mode(self.mode_id)


class _SettingsSearchInput(Input):
    """Borderless search input forwarding navigation keys to SettingsModal."""

    def on_key(self, event: events.Key) -> None:
        modal = self.screen
        if not isinstance(modal, SettingsModal):
            return
        if modal._capturing_id is not None:
            event.prevent_default()
            event.stop()
            modal._handle_capture_key(event)
            return
        k = (event.key or "").lower()
        if k == "down":
            event.prevent_default()
            event.stop()
            modal.move_cursor(1)
            modal._focus_list()
        elif k == "up":
            event.prevent_default()
            event.stop()
            modal.move_cursor(-1)
            modal._focus_list()
        elif k == "enter":
            event.prevent_default()
            event.stop()
            modal.activate_selected(1)
        elif k == "tab":
            event.prevent_default()
            event.stop()
            modal.cycle_tab(1)
        elif k in ("shift+tab", "backtab"):
            event.prevent_default()
            event.stop()
            modal.cycle_tab(-1)
        elif k == "escape" and self.value:
            event.prevent_default()
            event.stop()
            self.value = ""


class _SettingTextModal(ModalScreen[Optional[str]]):
    """Compact prompt modal for free-text settings such as models_dir."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("enter", "save", "Save"),
    ]

    def __init__(self, title: str, subtitle: str, value: str, placeholder: str = "", **kwargs):
        super().__init__(**kwargs)
        self._title = title
        self._subtitle = subtitle
        self._value = value
        self._placeholder = placeholder

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog"):
            with Horizontal(id="modal-header"):
                yield Static(self._title, id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield Static(f"[dim]{self._subtitle}[/]\n")
            yield Input(value=self._value, placeholder=self._placeholder, id="setting-text-input")

    def on_mount(self) -> None:
        self.query_one("#setting-text-input", Input).focus()

    @on(Input.Submitted, "#setting-text-input")
    def _on_submit(self) -> None:
        self.action_save()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_save(self) -> None:
        val = self.query_one("#setting-text-input", Input).value.strip()
        self.dismiss(val if val else self._placeholder)


class _SettingRow(Static):
    """Single clean row in SettingsModal with muted unselected values."""

    DEFAULT_CSS = """
    _SettingRow {
        width: 100%;
        height: 1;
        padding: 0 1;
        background: #000000;
    }
    _SettingRow:hover {
        background: #121720;
    }
    _SettingRow.is-selected,
    _SettingRow.is-selected:hover {
        background: #1c2430;
    }
    """

    def __init__(self, row_idx: int, item: Dict[str, Any], **kwargs):
        super().__init__("", **kwargs)
        self.row_idx = row_idx
        self.item = item

    def render_state(
        self,
        is_selected: bool,
        value_text: str,
        is_cycle: bool = False,
        is_action_like: bool = False,
        is_capturing: bool = False,
        row_width: int = 98,
        surface_hex: str = "#000000",
    ) -> None:
        self.set_class(is_selected, "is-selected")
        try:
            self.styles.background = "#1c2430" if is_selected else surface_hex
        except Exception:
            pass

        label = str(self.item.get("label") or "")

        if is_capturing:
            right_str = "[ Press key…  Esc cancel ]"
            right_style = "bold #d29922"
        elif is_selected:
            if is_cycle:
                right_str = f"‹ {value_text} ›"
            elif is_action_like:
                right_str = f"{value_text} ↵"
            else:
                right_str = value_text
            right_style = "bold #ffffff"
        else:
            right_str = value_text
            val_low = value_text.strip().lower()
            right_style = "#6e7681" if val_low in ("off", "none", "deny") else "#8b949e"

        left_prefix = "  "
        pad = max(2, row_width - len(left_prefix) - len(label) - len(right_str) - 2)

        t = Text(no_wrap=True, overflow="ellipsis")
        t.append(left_prefix)
        t.append(label, style="bold #ffffff" if is_selected else "#e6edf3")
        t.append(" " * pad)
        t.append(right_str, style=right_style)
        self.update(t)

    def on_click(self, event: events.Click) -> None:
        event.stop()
        scr = self.screen
        if isinstance(scr, SettingsModal):
            scr.on_row_clicked(self.row_idx)


class SettingsModal(ModalScreen[bool]):
    """Fullscreen CMDAI settings modal styled to match UsageModal."""

    TABS: List[Tuple[str, str]] = [
        ("appearance", "Appearance"),
        ("session", "Session & Chat"),
        ("keybinds", "Keybinds"),
        ("system", "System"),
    ]

    BINDINGS = [
        Binding("escape", "cancel", "Close"),
    ]

    DEFAULT_CSS = """
    SettingsModal {
        width: 100%;
        height: 100%;
        align: center top;
        background: #000000;
        padding: 0;
    }
    #settings-shell {
        width: 100%;
        height: 100%;
        background: #000000;
    }
    #settings-topbar {
        width: 100%;
        height: 1;
        background: #0d1117;
    }
    .settings-tab-btn {
        width: 1fr;
        height: 1;
        min-height: 1;
        border: none !important;
        content-align: center middle;
        text-align: center;
        background: #0d1117;
        color: #8b949e;
        padding: 0 2;
    }
    .settings-tab-btn:hover {
        background: #161b22;
        color: #e6edf3;
    }
    .settings-tab-btn.is-active,
    .settings-tab-btn.is-active:hover {
        background: #1c2430;
        color: #79c0ff;
        text-style: bold;
    }
    #settings-body-wrap {
        width: 100%;
        height: 1fr;
        align: center top;
        background: #000000;
        padding: 1 2 0 2;
    }
    #settings-column {
        width: 100%;
        max-width: 104;
        height: 100%;
        background: #000000;
    }
    #settings-search-row {
        width: 100%;
        height: 2;
        border-bottom: solid #21262d;
        margin: 0 0 1 0;
        background: #000000;
        align-vertical: middle;
    }
    #settings-search,
    #settings-search:focus,
    #settings-search.-focus {
        width: 1fr;
        height: 1;
        min-height: 1;
        max-height: 1;
        background: #000000 !important;
        background-tint: transparent;
        border: none !important;
        outline: none !important;
        padding: 0 1;
        margin: 0;
        color: #e6edf3;
    }
    #settings-esc {
        width: auto;
        height: 1;
        color: #6e7681;
        background: #000000;
        padding: 0 1;
    }
    #settings-scroll {
        width: 100%;
        height: 1fr;
        background: #000000;
        scrollbar-size-vertical: 0;
    }
    #settings-inner {
        width: 100%;
        height: auto;
        padding-bottom: 1;
        background: #000000;
    }
    .settings-group-hdr {
        width: 100%;
        height: 2;
        padding: 0 0 1 0;
        margin-top: 1;
        margin-bottom: 0;
        background: #000000;
    }
    .settings-group-hdr-first {
        margin-top: 0;
    }
    .perm-mode-btn {
        width: 1fr;
        height: 1;
        content-align: center middle;
        text-align: center;
        padding: 0 1;
        margin: 0;
        background: #0d1117;
        color: #8b949e;
    }
    .perm-mode-btn:hover {
        background: #161b22;
        color: #e6edf3;
    }
    .perm-mode-btn.is-active,
    .perm-mode-btn.is-active:hover {
        background: #1c2430;
        color: #79c0ff;
        text-style: bold;
    }
    .settings-empty {
        width: 100%;
        height: 3;
        color: #6e7681;
        content-align: center middle;
    }
    #settings-footer {
        width: 100%;
        height: 4;
        border-top: solid #21262d;
        padding: 0 1;
        background: #000000;
    }
    #settings-footer-desc {
        width: 100%;
        height: 1;
        margin-bottom: 1;
        color: #c9d1d9;
    }
    #settings-footer-hints {
        width: 100%;
        height: 1;
        color: #6e7681;
    }
    """

    def __init__(self, initial_tab: str = "appearance", **kwargs):
        super().__init__(**kwargs)
        self.settings = get_settings()
        valid_tabs = {tid for tid, _ in self.TABS}
        self.active_tab: str = initial_tab if initial_tab in valid_tabs else "appearance"
        self.selected_idx: int = 0
        self._capturing_id: Optional[str] = None
        self._status_notice: Tuple[str, str] = ("", "")
        self._visible_items: List[Dict[str, Any]] = []
        self._row_widgets: List[_SettingRow] = []
        # The permission bar is rebuilt on every search/resize. Fixed widget
        # IDs would collide with the previous copy while Textual prunes it, so
        # each rebuild gets a fresh suffix and the buttons are kept by reference.
        self._rebuild_token: int = 0
        self._perm_btn_map: Dict[str, _PermModeBtn] = {}

        cfg_mode = str(self.settings.config.get("agent", {}).get("mode") or "auto").lower()
        self._perm_mode: str = cfg_mode if cfg_mode in ("auto", "plan", "code") else "auto"
        self._catalog: List[Dict[str, Any]] = self._build_catalog()

    def compose(self) -> ComposeResult:
        with Vertical(id="settings-shell"):
            with Horizontal(id="settings-topbar"):
                for tid, tlabel in self.TABS:
                    cls = "settings-tab-btn is-active" if tid == self.active_tab else "settings-tab-btn"
                    yield _SettingsTabButton(tid, tlabel, id=f"settings-tab-{tid}", classes=cls)
            with Vertical(id="settings-body-wrap"):
                with Vertical(id="settings-column"):
                    with Horizontal(id="settings-search-row"):
                        yield _SettingsSearchInput(
                            placeholder="Search settings or keybinds... (Ctrl+F)",
                            id="settings-search",
                        )
                        yield Static("esc", id="settings-esc")
                    with VerticalScroll(id="settings-scroll"):
                        yield Vertical(id="settings-inner")
                    with Vertical(id="settings-footer"):
                        yield Static("", id="settings-footer-desc")
                        yield Static("", id="settings-footer-hints")

    def on_mount(self) -> None:
        self._rebuild_list()
        self._apply_modal_theme()
        self.call_after_refresh(self._focus_list)

    def on_resize(self, _event: events.Resize) -> None:
        self._rebuild_list()

    def _focus_list(self) -> None:
        try:
            self.set_focus(self.query_one("#settings-scroll", VerticalScroll))
        except Exception:
            pass

    def check_action(self, action: str, parameters: Tuple[Any, ...]) -> Optional[bool]:
        if action == "cancel" and self._capturing_id is not None:
            return False
        return True

    # ── Live Theme Preview inside SettingsModal ──────────────────────────────

    def _current_surface_hex(self) -> str:
        ui = self.settings.config.get("ui") or {}
        key = str(ui.get("surface", "pure-black") or "pure-black").lower()
        return _SURFACE_COLORS.get(key, "#000000")

    def _current_accent_hex(self) -> str:
        ui = self.settings.config.get("ui") or {}
        key = str(ui.get("accent", "blue") or "blue").lower()
        return _ACCENT_COLORS.get(key, "#58a6ff")

    def _apply_modal_theme(self) -> None:
        surf = self._current_surface_hex()
        acc = self._current_accent_hex()
        try:
            self.styles.background = surf
        except Exception:
            pass
        for wid in (
            "#settings-shell",
            "#settings-body-wrap",
            "#settings-column",
            "#settings-search-row",
            "#settings-search",
            "#settings-esc",
            "#settings-scroll",
            "#settings-inner",
            "#settings-footer",
        ):
            try:
                self.query_one(wid).styles.background = surf
            except Exception:
                pass
        try:
            for hdr in self.query(".settings-group-hdr"):
                hdr.styles.background = surf
        except Exception:
            pass
        try:
            for tid, _ in self.TABS:
                btn = self.query_one(f"#settings-tab-{tid}", _SettingsTabButton)
                btn.styles.color = acc if tid == self.active_tab else "#8b949e"
        except Exception:
            pass
        try:
            for pm, pbtn in self._perm_btn_map.items():
                pbtn.styles.color = acc if pm == self._perm_mode else "#8b949e"
        except Exception:
            pass

    # ── Settings Helpers & Catalog ───────────────────────────────────────────

    def _cycle_list(self, items: List[Any], current: Any, step: int) -> Any:
        if not items:
            return current
        if current in items:
            idx = items.index(current)
            return items[(idx + step) % len(items)]
        return items[0]

    def _toggle_bool_path(self, section: Optional[str], key: str, default: bool = False) -> None:
        if section is None:
            self.settings.config[key] = not bool(self.settings.config.get(key, default))
        else:
            blk = self.settings.config.setdefault(section, {})
            blk[key] = not bool(blk.get(key, default))
        self.settings.save_config()

    def _cycle_path(self, section: Optional[str], key: str, choices: List[Any], default: Any, step: int = 1) -> None:
        if section is None:
            cur = self.settings.config.get(key, default)
            self.settings.config[key] = self._cycle_list(choices, cur, step)
        else:
            blk = self.settings.config.setdefault(section, {})
            cur = blk.get(key, default)
            blk[key] = self._cycle_list(choices, cur, step)
        self.settings.save_config()

    def _get_mode_perm(self, pkey: str, default_val: str) -> str:
        by_mode = self.settings.config.get("permissions_by_mode") or {}
        if isinstance(by_mode, dict):
            m_dict = by_mode.get(self._perm_mode)
            if isinstance(m_dict, dict) and pkey in m_dict:
                return str(m_dict[pkey] or default_val).lower()
        perms = self.settings.config.get("permissions") or {}
        return str(perms.get(pkey, default_val) or default_val).lower()

    def _cycle_mode_perm(self, pkey: str, default_val: str, step: int) -> None:
        by_mode = self.settings.config.setdefault("permissions_by_mode", {})
        m_dict = by_mode.setdefault(self._perm_mode, {})
        cur = self._get_mode_perm(pkey, default_val)
        nxt = self._cycle_list(["allow", "ask", "deny"], cur, step)
        m_dict[pkey] = nxt

        active_mode = str(self.settings.config.get("agent", {}).get("mode") or "auto").lower()
        if self._perm_mode == active_mode:
            self.settings.config.setdefault("permissions", {})[pkey] = nxt
        self.settings.save_config()

    def cycle_perm_mode(self, step: int = 1) -> None:
        modes = ["auto", "plan", "code"]
        cur = modes.index(self._perm_mode) if self._perm_mode in modes else 0
        self.set_perm_mode(modes[(cur + step) % len(modes)])

    def set_perm_mode(self, mode_id: str) -> None:
        if mode_id not in ("auto", "plan", "code") or mode_id == self._perm_mode:
            return
        self._perm_mode = mode_id
        for pm, btn in self._perm_btn_map.items():
            try:
                btn.set_class(pm == mode_id, "is-active")
            except Exception:
                pass
        self._apply_modal_theme()
        self._refresh_visible_rows()
        self._update_footer()

    def _apply_live_appearance(self) -> None:
        self._apply_modal_theme()
        if hasattr(self.app, "apply_appearance_settings"):
            try:
                self.app.apply_appearance_settings()
            except Exception:
                pass

    def _build_catalog(self) -> List[Dict[str, Any]]:
        _bool = lambda v: "on" if v else "off"

        items: List[Dict[str, Any]] = [
            # ── APPEARANCE ───────────────────────────────────────────────────
            {
                "id": "ui_surface",
                "tab": "appearance",
                "group": "Theme & Colors",
                "label": "Surface Theme",
                "desc": "Background surface palette for home, chat, and settings.",
                "kind": "cycle",
                "live_ui": True,
                "get": lambda: str((self.settings.config.get("ui") or {}).get("surface", "pure-black") or "pure-black"),
                "act": lambda step: self._cycle_path("ui", "surface", ["pure-black", "github-dark", "midnight", "charcoal"], "pure-black", step),
            },
            {
                "id": "ui_accent",
                "tab": "appearance",
                "group": "Theme & Colors",
                "label": "Accent Color",
                "desc": "Primary accent color used for active tabs and highlights.",
                "kind": "cycle",
                "live_ui": True,
                "get": lambda: str((self.settings.config.get("ui") or {}).get("accent", "blue") or "blue"),
                "act": lambda step: self._cycle_path("ui", "accent", ["blue", "cyan", "emerald", "violet", "amber", "rose"], "blue", step),
            },
            {
                "id": "ui_hero_logo",
                "tab": "appearance",
                "group": "Theme & Colors",
                "label": "Hero Logo Style",
                "desc": "Display style of the CMDAI title on the home screen.",
                "kind": "cycle",
                "live_ui": True,
                "get": lambda: str((self.settings.config.get("ui") or {}).get("hero_logo", "full") or "full"),
                "act": lambda step: self._cycle_path("ui", "hero_logo", ["full", "compact", "hidden"], "full", step),
            },
            {
                "id": "ui_hero_version",
                "tab": "appearance",
                "group": "Theme & Colors",
                "label": "Show Hero Version",
                "desc": "Display current version tag in the bottom-right corner of the home screen.",
                "kind": "bool",
                "live_ui": True,
                "get": lambda: _bool(bool((self.settings.config.get("ui") or {}).get("show_hero_version", True))),
                "act": lambda _step: self._toggle_bool_path("ui", "show_hero_version", True),
            },
            {
                "id": "ui_session_tabs",
                "tab": "appearance",
                "group": "Layout & Chrome",
                "label": "Session Tabs Bar",
                "desc": "Visibility of the top multi-session tab bar (auto / always / off).",
                "kind": "cycle",
                "live_ui": True,
                "get": lambda: str((self.settings.config.get("ui") or {}).get("session_tabs", "auto") or "auto"),
                "act": lambda step: self._cycle_path("ui", "session_tabs", ["auto", "always", "off"], "auto", step),
            },
            {
                "id": "ui_timeline_rail",
                "tab": "appearance",
                "group": "Layout & Chrome",
                "label": "Timeline Rail",
                "desc": "Show the vertical turn-navigation dot rail on the left side of chat.",
                "kind": "bool",
                "live_ui": True,
                "get": lambda: _bool(bool((self.settings.config.get("ui") or {}).get("timeline_rail", True))),
                "act": lambda _step: self._toggle_bool_path("ui", "timeline_rail", True),
            },
            {
                "id": "ui_chat_scrollbar",
                "tab": "appearance",
                "group": "Layout & Chrome",
                "label": "Chat Scrollbar",
                "desc": "Show vertical scrollbar track on the chat viewport.",
                "kind": "bool",
                "live_ui": True,
                "get": lambda: _bool(bool((self.settings.config.get("ui") or {}).get("chat_scrollbar", False))),
                "act": lambda _step: self._toggle_bool_path("ui", "chat_scrollbar", False),
            },
            {
                "id": "ui_chat_density",
                "tab": "appearance",
                "group": "Layout & Chrome",
                "label": "Chat Density",
                "desc": "Horizontal & vertical chat padding density (compact / comfortable / spacious).",
                "kind": "cycle",
                "live_ui": True,
                "get": lambda: str((self.settings.config.get("ui") or {}).get("chat_density", "comfortable") or "comfortable"),
                "act": lambda step: self._cycle_path("ui", "chat_density", ["compact", "comfortable", "spacious"], "comfortable", step),
            },
            {
                "id": "ui_animations",
                "tab": "appearance",
                "group": "Messages & Motion",
                "label": "Animations",
                "desc": "Animate thinking/loading indicators (⌬ / ✻) during generation.",
                "kind": "bool",
                "get": lambda: _bool(bool(self.settings.config.get("settings", {}).get("enable_thinking_animation", True))),
                "act": lambda _step: self._toggle_bool_path("settings", "enable_thinking_animation", True),
            },
            {
                "id": "ui_timestamps",
                "tab": "appearance",
                "group": "Messages & Motion",
                "label": "Show Timestamps",
                "desc": "Display message timestamps in conversation cards.",
                "kind": "bool",
                "get": lambda: _bool(bool((self.settings.config.get("ui") or {}).get("show_timestamps", True))),
                "act": lambda _step: self._toggle_bool_path("ui", "show_timestamps", True),
            },
            {
                "id": "ui_token_speed",
                "tab": "appearance",
                "group": "Messages & Motion",
                "label": "Show Token Speed",
                "desc": "Show tokens/s generation speed in assistant turn footers.",
                "kind": "bool",
                "get": lambda: _bool(bool((self.settings.config.get("ui") or {}).get("show_token_speed", True))),
                "act": lambda _step: self._toggle_bool_path("ui", "show_token_speed", True),
            },
            {
                "id": "ui_expand_thinking",
                "tab": "appearance",
                "group": "Messages & Motion",
                "label": "Expand Thinking by Default",
                "desc": "Automatically expand reasoning blocks instead of collapsing them.",
                "kind": "bool",
                "get": lambda: _bool(bool((self.settings.config.get("ui") or {}).get("expand_thinking", False))),
                "act": lambda _step: self._toggle_bool_path("ui", "expand_thinking", False),
            },
            {
                "id": "ui_bottom_token_bar",
                "tab": "appearance",
                "group": "Layout & Chrome",
                "label": "Bottom Token & Path Bar",
                "desc": "Show the 1-line live token counter and workspace path under the input card.",
                "kind": "bool",
                "get": lambda: _bool(bool((self.settings.config.get("ui") or {}).get("show_bottom_token_bar", True))),
                "act": lambda _step: self._toggle_bool_path("ui", "show_bottom_token_bar", True),
            },
            {
                "id": "ui_token_bar_format",
                "tab": "appearance",
                "group": "Layout & Chrome",
                "label": "Token Bar Format",
                "desc": "Display style for the bottom token counter (short / percent / session).",
                "kind": "cycle",
                "get": lambda: str((self.settings.config.get("ui") or {}).get("token_bar_format", "short") or "short"),
                "act": lambda step: self._cycle_path("ui", "token_bar_format", ["short", "percent", "session"], "short", step),
            },
            {
                "id": "ui_auto_expand_write",
                "tab": "appearance",
                "group": "Messages & Motion",
                "label": "Auto-Expand Write Tool",
                "desc": "Expand write tool preview while generating and collapse automatically when done.",
                "kind": "bool",
                "get": lambda: _bool(bool((self.settings.config.get("ui") or {}).get("auto_expand_write", True))),
                "act": lambda _step: self._toggle_bool_path("ui", "auto_expand_write", True),
            },
            {
                "id": "ui_show_tool_elapsed",
                "tab": "appearance",
                "group": "Messages & Motion",
                "label": "Show Tool Elapsed Time",
                "desc": "Show execution duration next to tool headers.",
                "kind": "bool",
                "get": lambda: _bool(bool((self.settings.config.get("ui") or {}).get("show_tool_elapsed", True))),
                "act": lambda _step: self._toggle_bool_path("ui", "show_tool_elapsed", True),
            },
            {
                "id": "ui_diff_view_style",
                "tab": "appearance",
                "group": "Messages & Motion",
                "label": "Diff View Style",
                "desc": "Preferred layout when inspecting file diffs.",
                "kind": "cycle",
                "get": lambda: str((self.settings.config.get("ui") or {}).get("diff_view_style", "inline") or "inline"),
                "act": lambda step: self._cycle_path("ui", "diff_view_style", ["inline", "side-by-side", "compact"], "inline", step),
            },
            # ── SESSION & CHAT ───────────────────────────────────────────────
            {
                "id": "ses_scroll_on_send",
                "tab": "session",
                "group": "Interaction",
                "label": "Scroll on Send",
                "desc": "Viewport behavior when sending a new prompt (jump to latest / keep position).",
                "kind": "cycle",
                "get": lambda: str((self.settings.config.get("ui") or {}).get("scroll_on_send", "jump to latest") or "jump to latest"),
                "act": lambda step: self._cycle_path("ui", "scroll_on_send", ["jump to latest", "keep position"], "jump to latest", step),
            },
            {
                "id": "ses_auto_copy",
                "tab": "session",
                "group": "Interaction",
                "label": "Auto-copy Selection",
                "desc": "Automatically copy highlighted chat text to clipboard.",
                "kind": "bool",
                "get": lambda: _bool(bool(self.settings.config.get("settings", {}).get("auto_copy_selection", True))),
                "act": lambda _step: self._toggle_bool_path("settings", "auto_copy_selection", True),
            },
            {
                "id": "ses_confirm_exit",
                "tab": "session",
                "group": "Interaction",
                "label": "Confirm Exit",
                "desc": "Ask for confirmation before quitting CMDAI.",
                "kind": "bool",
                "get": lambda: _bool(bool(self.settings.config.get("settings", {}).get("confirm_exit", False))),
                "act": lambda _step: self._toggle_bool_path("settings", "confirm_exit", False),
            },
            {
                "id": "ses_hide_hints",
                "tab": "session",
                "group": "Interaction",
                "label": "Hide Context on Type",
                "desc": "Collapse auxiliary hero hints cleanly while typing a prompt.",
                "kind": "bool",
                "get": lambda: _bool(bool(self.settings.config.get("settings", {}).get("hide_context_on_type", True))),
                "act": lambda _step: self._toggle_bool_path("settings", "hide_context_on_type", True),
            },
            {
                "id": "ses_auto_name",
                "tab": "session",
                "group": "Interaction",
                "label": "Auto-name Sessions",
                "desc": "Automatically generate a concise session title after the first prompt.",
                "kind": "bool",
                "get": lambda: _bool(bool((self.settings.config.get("ui") or {}).get("auto_name_sessions", True))),
                "act": lambda _step: self._toggle_bool_path("ui", "auto_name_sessions", True),
            },
            {
                "id": "ses_notifications",
                "tab": "session",
                "group": "Interaction",
                "label": "Desktop Notifications",
                "desc": "Send OS toast notification when a long agent turn finishes.",
                "kind": "bool",
                "get": lambda: _bool(bool((self.settings.config.get("ui") or {}).get("desktop_notifications", True))),
                "act": lambda _step: self._toggle_bool_path("ui", "desktop_notifications", True),
            },
            {
                "id": "ag_auto_ro",
                "tab": "session",
                "group": "Agent & Orchestrator",
                "label": "Auto-approve Read-only Tools",
                "desc": "Skip confirmation prompts for safe read-only file/search tools.",
                "kind": "bool",
                "get": lambda: _bool(bool(self.settings.config.get("agent", {}).get("auto_approve_readonly", True))),
                "act": lambda _step: self._toggle_bool_path("agent", "auto_approve_readonly", True),
            },
            {
                "id": "orch_handoffs",
                "tab": "session",
                "group": "Agent & Orchestrator",
                "label": "Orchestrator Max Handoffs",
                "desc": "Maximum Planner ↔ Coder handoff cycles per orchestrator turn. 0 = unlimited.",
                "kind": "cycle",
                "get": lambda: (
                    "unlimited"
                    if int(self.settings.config.get("orchestrator", {}).get("max_handoffs", 0) or 0) <= 0
                    else str(int(self.settings.config.get("orchestrator", {}).get("max_handoffs", 0) or 0))
                ),
                "act": lambda step: self._cycle_path(
                    "orchestrator",
                    "max_handoffs",
                    [0, 1, 2, 3, 4, 6, 8, 12],
                    0,
                    step,
                ),
            },
            {
                "id": "sess_auto_compact_threshold",
                "tab": "session",
                "group": "Context & Resilience",
                "label": "Auto-Compact Threshold",
                "desc": "Context fill percentage that triggers automatic conversation summarizing.",
                "kind": "cycle",
                "get": lambda: f"{int((self.settings.config.get('session') or {}).get('auto_compact_threshold', 97) or 97)}%",
                "act": lambda step: self._cycle_path("session", "auto_compact_threshold", [70, 80, 90, 95, 97], 97, step),
            },
            {
                "id": "sess_auto_retry_count",
                "tab": "session",
                "group": "Context & Resilience",
                "label": "Auto-Retry on API Error",
                "desc": "Automatic retry attempts on transient network, timeout, or 429 errors.",
                "kind": "cycle",
                "get": lambda: (
                    "off"
                    if int((self.settings.config.get("session") or {}).get("auto_retry_count", 10) if (self.settings.config.get("session") or {}).get("auto_retry_count", 10) is not None else 10) <= 0
                    else f"{int((self.settings.config.get('session') or {}).get('auto_retry_count', 10) if (self.settings.config.get('session') or {}).get('auto_retry_count', 10) is not None else 10)}x"
                ),
                "act": lambda step: self._cycle_path("session", "auto_retry_count", [0, 1, 3, 5, 10], 10, step),
            },
            {
                "id": "sess_checkpoint_limit",
                "tab": "session",
                "group": "Context & Resilience",
                "label": "Checkpoint History Limit",
                "desc": "Maximum number of file checkpoints retained on disk (0 = unlimited).",
                "kind": "cycle",
                "get": lambda: (
                    "unlimited"
                    if int((self.settings.config.get("session") or {}).get("checkpoint_limit", 0) or 0) <= 0
                    else str(int((self.settings.config.get("session") or {}).get("checkpoint_limit", 0) or 0))
                ),
                "act": lambda step: self._cycle_path("session", "checkpoint_limit", [10, 25, 50, 0], 0, step),
            },
            {
                "id": "sess_workspace_write_guard",
                "tab": "session",
                "group": "Safety & Alerts",
                "label": "Workspace Write Guard",
                "desc": "Policy when a tool attempts to write/edit outside the active workspace directory.",
                "kind": "cycle",
                "get": lambda: str((self.settings.config.get("session") or {}).get("workspace_write_guard", "ask") or "ask"),
                "act": lambda step: self._cycle_path("session", "workspace_write_guard", ["ask", "deny", "allow"], "ask", step),
            },
            {
                "id": "sess_sound_on_finish",
                "tab": "session",
                "group": "Safety & Alerts",
                "label": "Sound / Bell on Finish",
                "desc": "Ring terminal bell when an assistant turn finishes.",
                "kind": "cycle",
                "get": lambda: str((self.settings.config.get("session") or {}).get("sound_on_finish", "off") or "off"),
                "act": lambda step: self._cycle_path("session", "sound_on_finish", ["off", "bell"], "off", step),
            },
        ]

        perm_specs = [
            ("read", "Read File Permission", "Permission policy for the 'read' file inspection tool.", "allow"),
            ("ls", "List Directory Permission", "Permission policy for the 'ls' directory listing tool.", "allow"),
            ("glob", "Glob Search Permission", "Permission policy for pattern file matching ('glob').", "allow"),
            ("search", "Text Search Permission", "Permission policy for content grep ('search').", "allow"),
            ("write", "Write File Permission", "Permission policy for creating/overwriting files ('write').", "ask"),
            ("edit", "Edit File Permission", "Permission policy for patching existing files ('edit').", "ask"),
        ]
        for pkey, plabel, pdesc, pdef in perm_specs:
            items.append({
                "id": f"perm_{pkey}",
                "tab": "session",
                "group": "Tool Permissions",
                "label": plabel,
                "desc": pdesc,
                "kind": "cycle",
                "get": lambda pk=pkey, pd=pdef: self._get_mode_perm(pk, pd),
                "act": lambda step, pk=pkey, pd=pdef: self._cycle_mode_perm(pk, pd, step),
            })

        # ── KEYBINDS ─────────────────────────────────────────────────────────
        for spec in KEYBIND_SPECS:
            kb_id = spec["id"]
            items.append({
                "id": f"kb_{kb_id}",
                "kb_id": kb_id,
                "tab": "keybinds",
                "group": "Keyboard Shortcuts",
                "label": spec["label"],
                "desc": f"{spec['desc']} (default: {format_key_display(spec['default'])})",
                "kind": "keybind",
                "get": lambda kid=kb_id, dflt=spec["default"]: self._format_kb_value(kid, dflt),
                "act": lambda _step, kid=kb_id: self._begin_capture(kid),
            })

        # ── SYSTEM ───────────────────────────────────────────────────────────
        items.extend([
            {
                "id": "sys_flash_attn",
                "tab": "system",
                "group": "GGUF & Models",
                "label": "Flash Attention (GGUF)",
                "desc": "Use Flash Attention kernels during local GGUF context processing.",
                "kind": "bool",
                "get": lambda: _bool(bool(self.settings.config.get("flash_attn", True))),
                "act": lambda _step: self._toggle_bool_path(None, "flash_attn", True),
            },
            {
                "id": "sys_kv_cache",
                "tab": "system",
                "group": "GGUF & Models",
                "label": "KV Cache Type (GGUF)",
                "desc": "KV cache quantization format for local GGUF memory efficiency.",
                "kind": "cycle",
                "get": lambda: str(self.settings.config.get("kv_cache_type", "auto") or "auto").lower(),
                "act": lambda step: self._cycle_path(None, "kv_cache_type", ["auto", "f16", "q8_0", "q4_0"], "auto", step),
            },
            {
                "id": "sys_models_dir",
                "tab": "system",
                "group": "GGUF & Models",
                "label": "Models Directory",
                "desc": "Folder where local GGUF model files are stored and scanned.",
                "kind": "text",
                "get": lambda: str(self.settings.config.get("models_dir", "models") or "models"),
                "act": self._act_edit_models_dir,
            },
            {
                "id": "sys_server_enabled",
                "tab": "system",
                "group": "Server & Security",
                "label": "Background API Server",
                "desc": "Serve local OpenAI-compatible HTTP bridge endpoints.",
                "kind": "bool",
                "get": lambda: _bool(bool((self.settings.config.get("server") or {}).get("enabled", True))),
                "act": lambda _step: self._toggle_bool_path("server", "enabled", True),
            },
            {
                "id": "sys_server_host",
                "tab": "system",
                "group": "Server & Security",
                "label": "Background API Host",
                "desc": "Bind address for the background HTTP bridge (restart to apply).",
                "kind": "cycle",
                "get": lambda: str((self.settings.config.get("server") or {}).get("host", "127.0.0.1") or "127.0.0.1"),
                "act": lambda step: self._cycle_path("server", "host", ["127.0.0.1", "0.0.0.0"], "127.0.0.1", step),
            },
            {
                "id": "sys_server_port",
                "tab": "system",
                "group": "Server & Security",
                "label": "Background API Port",
                "desc": "TCP port for the background HTTP API server.",
                "kind": "cycle",
                "get": lambda: str(int((self.settings.config.get("server") or {}).get("port", 8080) or 8080)),
                "act": lambda step: self._cycle_path("server", "port", [8080, 11434, 8000, 5000, 3000], 8080, step),
            },
            {
                "id": "sys_keyring",
                "tab": "system",
                "group": "Server & Security",
                "label": "API Keyring (Win Creds)",
                "desc": "Store API keys in OS Credential Manager instead of config.json.",
                "kind": "bool",
                "get": lambda: _bool(bool(self.settings.config.get("settings", {}).get("use_system_keyring", False))),
                "act": self._act_toggle_keyring,
            },
            {
                "id": "sys_diag_log_level",
                "tab": "system",
                "group": "Diagnostics",
                "label": "Diagnostic Log Level",
                "desc": "Level of internal error/debug logging written to logs/cmdai.log.",
                "kind": "cycle",
                "get": lambda: str((self.settings.config.get("system") or {}).get("diag_log_level", "errors") or "errors"),
                "act": lambda step: self._cycle_path("system", "diag_log_level", ["off", "errors", "warning", "debug"], "errors", step),
            },
            {
                "id": "sys_launcher",
                "tab": "system",
                "group": "Server & Security",
                "label": "Install Global Launcher",
                "desc": "Install 'cmdai' / 'cmdai code' global CLI launcher to system PATH.",
                "kind": "action",
                "get": lambda: "Run installer",
                "act": lambda _step: self._act_install_launcher(),
            },
        ])
        return items

    # ── Specialized Action Handlers ──────────────────────────────────────────

    def _act_edit_models_dir(self, _step: int) -> None:
        cur = str(self.settings.config.get("models_dir", "models") or "models")

        def _done(val: Optional[str]) -> None:
            if val is not None:
                self.settings.set("models_dir", val)
                self._refresh_visible_rows()
                self._update_footer()

        self.app.push_screen(
            _SettingTextModal(
                "Models Directory",
                "Enter path to GGUF models folder (relative or absolute):",
                cur,
                placeholder="models",
            ),
            _done,
        )

    def _act_toggle_keyring(self, _step: int) -> None:
        sdict = self.settings.config.setdefault("settings", {})
        want_on = not bool(sdict.get("use_system_keyring", False))
        if want_on:
            try:
                import keyring  # noqa: F401
            except ImportError:
                self._status_notice = ("Package 'keyring' is not installed (pip install keyring).", "bold #d29922")
                self.app.notify(
                    "Package 'keyring' is not installed. Run: pip install keyring",
                    title="API Keyring",
                    severity="warning",
                    timeout=4.0,
                )
                return
        sdict["use_system_keyring"] = want_on
        self.settings.save_config()

    def _act_install_launcher(self) -> None:
        install_global_launcher(silent=False)
        self._status_notice = ("Global CLI launcher installer finished.", "#8b949e")

    # ── Keybinds Helpers ─────────────────────────────────────────────────────

    def _format_kb_value(self, kb_id: str, default_key: str) -> str:
        cur = get_effective_keybinds(self.settings).get(kb_id, default_key)
        if cur == "none":
            return "none"
        disp = format_key_display(cur)
        changed = normalize_key_name(cur) != normalize_key_name(default_key)
        return f"* {disp}" if changed else disp

    def _begin_capture(self, kb_id: str) -> None:
        self._capturing_id = kb_id
        self._status_notice = ("Press the desired key combination (Esc cancels)...", "bold #d29922")
        self._focus_list()
        self._refresh_visible_rows()
        self._update_footer()

    def _handle_capture_key(self, event: events.Key) -> None:
        kb_id = self._capturing_id
        if not kb_id:
            return
        k = (event.key or "").lower()
        if k == "escape":
            self._capturing_id = None
            self._status_notice = ("", "")
            self._refresh_visible_rows()
            self._update_footer()
            return
        ok, msg = set_keybind(self.settings, kb_id, k, save=True)
        if not ok:
            self._status_notice = (msg, "bold #f85149")
            return
        self._capturing_id = None
        self._status_notice = (msg, "bold #d29922" if "Warning:" in msg else "#8b949e")
        if hasattr(self.app, "apply_configured_keybinds"):
            try:
                self.app.apply_configured_keybinds()
            except Exception:
                pass
        self._refresh_visible_rows()
        self._update_footer()

    # ── List Filtering, Rendering & Navigation ───────────────────────────────

    def _current_query(self) -> str:
        try:
            return self.query_one("#settings-search", Input).value.strip().lower()
        except Exception:
            return ""

    def _inner_width(self) -> int:
        try:
            w = int(self.query_one("#settings-column").size.width or 0)
            if w > 30:
                return min(104, w)
        except Exception:
            pass
        try:
            sw = int(self.app.size.width or 104)
            return max(48, min(104, sw - 6))
        except Exception:
            return 98

    def _section_heading(self, title: str, avail_w: int) -> Text:
        """Render gray section heading with subtle horizontal rule."""
        t = Text(no_wrap=True)
        t.append(title, style="bold #8b949e")
        rule_len = max(6, avail_w - len(title) - 3)
        t.append("  " + ("─" * rule_len), style="#21262d")
        return t

    def _rebuild_list(self) -> None:
        try:
            container = self.query_one("#settings-inner", Vertical)
        except Exception:
            return
        container.remove_children()
        self._row_widgets = []
        self._visible_items = []

        q = self._current_query()
        if q:
            pool = [
                it for it in self._catalog
                if q in it["label"].lower()
                or q in it["desc"].lower()
                or q in it["group"].lower()
                or q in it["tab"].lower()
            ]
        else:
            pool = [it for it in self._catalog if it["tab"] == self.active_tab]

        if not pool:
            container.mount(Static("No matching settings.", classes="settings-empty"))
            self.selected_idx = 0
            self._update_footer()
            return

        avail_w = self._inner_width()
        tab_names = dict(self.TABS)
        last_group = ""
        row_idx = 0
        to_mount = []
        for it in pool:
            grp_title = f"{tab_names.get(it['tab'], it['tab'])} · {it['group']}" if q else it["group"]
            if grp_title != last_group:
                cls = "settings-group-hdr settings-group-hdr-first" if row_idx == 0 else "settings-group-hdr"
                to_mount.append(Static(self._section_heading(grp_title, avail_w), classes=cls))
                if it["group"] == "Tool Permissions":
                    self._rebuild_token += 1
                    tok = self._rebuild_token
                    btn_auto = _PermModeBtn(
                        "auto",
                        "auto",
                        id=f"perm-mode-auto-{tok}",
                        classes="perm-mode-btn is-active" if self._perm_mode == "auto" else "perm-mode-btn",
                    )
                    btn_plan = _PermModeBtn(
                        "plan",
                        "plan",
                        id=f"perm-mode-plan-{tok}",
                        classes="perm-mode-btn is-active" if self._perm_mode == "plan" else "perm-mode-btn",
                    )
                    btn_code = _PermModeBtn(
                        "code",
                        "code",
                        id=f"perm-mode-code-{tok}",
                        classes="perm-mode-btn is-active" if self._perm_mode == "code" else "perm-mode-btn",
                    )
                    bar = _PermModeBar(
                        btn_auto,
                        btn_plan,
                        btn_code,
                        id=f"perm-mode-bar-{tok}",
                    )
                    self._perm_btn_map = {"auto": btn_auto, "plan": btn_plan, "code": btn_code}
                    to_mount.append(bar)
                    self._row_widgets.append(bar)
                    self._visible_items.append({
                        "id": "_perm_mode_bar",
                        "tab": "session",
                        "group": "Tool Permissions",
                        "label": "Permission Mode",
                        "desc": "Select agent mode (auto / plan / code) to edit its tool permissions (←→ / Enter).",
                        "kind": "perm_mode",
                        "get": lambda: self._perm_mode,
                        "act": lambda step: self.cycle_perm_mode(step),
                    })
                    row_idx += 1
                last_group = grp_title
            row_w = _SettingRow(row_idx, it)
            to_mount.append(row_w)
            self._row_widgets.append(row_w)
            self._visible_items.append(it)
            row_idx += 1
        container.mount_all(to_mount)

        self.selected_idx = max(0, min(len(self._visible_items) - 1, self.selected_idx))
        self._apply_modal_theme()
        self._refresh_visible_rows()
        self._update_footer()

    def _refresh_visible_rows(self) -> None:
        rw = self._inner_width()
        surf = self._current_surface_hex()
        acc = self._current_accent_hex()
        for idx, row_w in enumerate(self._row_widgets):
            it = self._visible_items[idx]
            is_sel = idx == self.selected_idx
            if isinstance(row_w, _PermModeBar):
                row_w.render_state(
                    is_selected=is_sel,
                    active_mode=self._perm_mode,
                    accent_hex=acc,
                    surface_hex=surf,
                )
                continue
            val_txt = str(it["get"]())
            is_cap = bool(self._capturing_id and it.get("kb_id") == self._capturing_id)
            kind = it.get("kind", "")
            row_w.render_state(
                is_selected=is_sel,
                value_text=val_txt,
                is_cycle=(kind == "cycle"),
                is_action_like=(kind in ("text", "action", "keybind")),
                is_capturing=is_cap,
                row_width=rw,
                surface_hex=surf,
            )

    def _update_footer(self) -> None:
        try:
            desc_w = self.query_one("#settings-footer-desc", Static)
            hints_w = self.query_one("#settings-footer-hints", Static)
        except Exception:
            return

        if self._status_notice[0]:
            notice_txt, notice_style = self._status_notice
            desc_w.update(Text(notice_txt, style=notice_style))
        elif self._visible_items and 0 <= self.selected_idx < len(self._visible_items):
            desc_w.update(Text(self._visible_items[self.selected_idx]["desc"], style="#c9d1d9"))
        else:
            desc_w.update(Text("Type to filter settings across all sections.", style="#6e7681"))

        if self._capturing_id:
            hints = "Press any Ctrl/Alt/Fn combination   ·   Esc Cancel"
        elif self._visible_items and self._visible_items[self.selected_idx].get("kind") == "keybind":
            hints = "↑↓ Navigate   Enter Rebind   Del Disable   Alt+R Reset   Ctrl+R Reset all   Tab Switch tab   Esc Close"
        else:
            hints = "↑↓ Navigate   ←→ / Enter Change   Ctrl+F Search   Tab Switch tab   Esc Close"
        hints_w.update(Text(hints, style="#6e7681"))

    def switch_tab(self, tab_id: str) -> None:
        valid = {tid for tid, _ in self.TABS}
        if tab_id not in valid or tab_id == self.active_tab:
            return
        self._capturing_id = None
        self._status_notice = ("", "")
        self.active_tab = tab_id
        self.selected_idx = 0
        for tid, _ in self.TABS:
            try:
                btn = self.query_one(f"#settings-tab-{tid}", _SettingsTabButton)
                btn.set_class(tid == tab_id, "is-active")
            except Exception:
                pass
        self._rebuild_list()
        try:
            self.query_one("#settings-scroll", VerticalScroll).scroll_to(y=0, animate=False, immediate=True)
        except Exception:
            pass

    def cycle_tab(self, delta: int) -> None:
        ids = [tid for tid, _ in self.TABS]
        cur_i = ids.index(self.active_tab) if self.active_tab in ids else 0
        self.switch_tab(ids[(cur_i + delta) % len(ids)])

    def move_cursor(self, delta: int) -> None:
        if not self._visible_items:
            return
        self._status_notice = ("", "")
        self.selected_idx = (self.selected_idx + delta) % len(self._visible_items)
        self._refresh_visible_rows()
        self._update_footer()
        try:
            scroll = self.query_one("#settings-scroll", VerticalScroll)
            row_w = self._row_widgets[self.selected_idx]
            scroll.scroll_to_widget(row_w, animate=False)
        except Exception:
            pass

    def activate_selected(self, step: int = 1) -> None:
        if not self._visible_items or not (0 <= self.selected_idx < len(self._visible_items)):
            return
        self._status_notice = ("", "")
        item = self._visible_items[self.selected_idx]
        item["act"](step)
        if item.get("live_ui"):
            self._apply_live_appearance()
        self._refresh_visible_rows()
        self._update_footer()

    def on_row_clicked(self, row_idx: int) -> None:
        if self._capturing_id is not None:
            return
        self.selected_idx = max(0, min(len(self._visible_items) - 1, row_idx))
        self.activate_selected(1)
        self._focus_list()

    @on(Input.Changed, "#settings-search")
    def on_search_changed(self, _event: Input.Changed) -> None:
        self._capturing_id = None
        self._status_notice = ("", "")
        self.selected_idx = 0
        self._rebuild_list()

    def on_key(self, event: events.Key) -> None:
        if self._capturing_id is not None:
            event.prevent_default()
            event.stop()
            self._handle_capture_key(event)
            return

        search_inp = self.query_one("#settings-search", Input)
        if search_inp.has_focus:
            return

        k = (event.key or "").lower()
        if k == "up":
            event.prevent_default()
            event.stop()
            self.move_cursor(-1)
        elif k == "down":
            event.prevent_default()
            event.stop()
            self.move_cursor(1)
        elif k == "left":
            event.prevent_default()
            event.stop()
            self.activate_selected(-1)
        elif k in ("right", "enter", "space"):
            event.prevent_default()
            event.stop()
            self.activate_selected(1)
        elif k == "tab":
            event.prevent_default()
            event.stop()
            self.cycle_tab(1)
        elif k in ("shift+tab", "backtab"):
            event.prevent_default()
            event.stop()
            self.cycle_tab(-1)
        elif k == "ctrl+f":
            event.prevent_default()
            event.stop()
            search_inp.focus()
        elif k in ("delete", "backspace"):
            if self._visible_items and self._visible_items[self.selected_idx].get("kind") == "keybind":
                event.prevent_default()
                event.stop()
                kid = self._visible_items[self.selected_idx]["kb_id"]
                set_keybind(self.settings, kid, "none", save=True)
                if hasattr(self.app, "apply_configured_keybinds"):
                    self.app.apply_configured_keybinds()
                self._status_notice = ("Keybind disabled (none).", "#8b949e")
                self._refresh_visible_rows()
                self._update_footer()
        elif k == "alt+r":
            if self._visible_items and self._visible_items[self.selected_idx].get("kind") == "keybind":
                event.prevent_default()
                event.stop()
                kid = self._visible_items[self.selected_idx]["kb_id"]
                _ok, msg = reset_keybind(self.settings, kid, save=True)
                if hasattr(self.app, "apply_configured_keybinds"):
                    self.app.apply_configured_keybinds()
                self._status_notice = (msg or "Keybind reset to default.", "#8b949e")
                self._refresh_visible_rows()
                self._update_footer()
        elif k == "ctrl+r":
            if self.active_tab == "keybinds" or (self._visible_items and self._visible_items[self.selected_idx].get("kind") == "keybind"):
                event.prevent_default()
                event.stop()
                reset_all_keybinds(self.settings, save=True)
                if hasattr(self.app, "apply_configured_keybinds"):
                    self.app.apply_configured_keybinds()
                self._status_notice = ("All keybinds reset to defaults.", "#8b949e")
                self._refresh_visible_rows()
                self._update_footer()

    def action_cancel(self) -> None:
        if self._capturing_id is not None:
            self._capturing_id = None
            self._status_notice = ("", "")
            self._refresh_visible_rows()
            self._update_footer()
            return
        self.dismiss(True)


class LoaderModal(ModalScreen[Optional[str]]):
    """Modal for switching local GGUF accelerator loader."""

    BINDINGS = [
        Binding("escape", "cancel", "Close"),
        Binding("enter", "select_loader", "Select"),
    ]

    LOADERS = ["cpu", "cuda", "vulkan"]

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog"):
            with Horizontal(id="modal-header"):
                yield Static("Select GGUF Engine Loader", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")

            yield OptionList(
                Option("  CPU (llama-cpp-python default)"),
                Option("  CUDA 12.4 (NVIDIA GPU Acceleration)"),
                Option("  Vulkan (Cross-vendor GPU Acceleration)"),
                id="modal-list",
            )

    def on_mount(self) -> None:
        curr = get_settings().config.get("active_loader", "cpu").lower()
        ol = self.query_one("#modal-list", OptionList)
        ol.highlighted = self.LOADERS.index(curr) if curr in self.LOADERS else 0
        ol.focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_select_loader(self) -> None:
        ol = self.query_one("#modal-list", OptionList)
        selected_loader = "cpu"
        if ol.highlighted is not None and ol.highlighted < len(self.LOADERS):
            selected_loader = self.LOADERS[ol.highlighted]
            get_settings().set("active_loader", selected_loader)
        self.dismiss(selected_loader)

    @on(OptionList.OptionSelected)
    def on_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.action_select_loader()
