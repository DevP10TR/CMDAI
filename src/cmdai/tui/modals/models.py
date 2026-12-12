"""`/models`: single-modal OpenCode-style picker with in-place Providers -> Models navigation."""

import time
from typing import Any, Dict, List, Optional, Tuple

from rich.text import Text
from textual import events, on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option

from ...core import model_catalog as MC
from ...core.providers import PROVIDERS_CATALOG, fetch_remote_models, has_reasoning, load_custom_providers
from ...core.settings import get_settings
from .add_model import AddModelModal
from .add_provider import AddProviderModal
from .api_key import ApiKeyModal

# Providers that run on this machine and need no key.
LOCAL_PROVIDERS = ("local_gguf", "ollama", "lmstudio", "vllm")
LOCAL_SECTION_ORDER = ("local_gguf", "localllmapi", "ollama", "lmstudio", "vllm")

# A card that can be opened without a key.
KEYLESS = ("openrouter",) + LOCAL_PROVIDERS

TOP_PROVIDER = "local_gguf"

SPINNER_FRAMES = ["⌬", "✻"]
SPINNER_INTERVAL = 0.18

_OPENCODE_MODAL_CSS = """
#modal-dialog.models-oc-dialog {
    width: 82;
    max-width: 92%;
    height: 24;
    max-height: 84%;
    background: #0d1117 !important;
    border: none;
    padding: 1 2;
}
#modal-dialog.models-oc-dialog #models-top-bar {
    width: 100%;
    height: 1;
    margin: 0 0 1 0;
    background: #0d1117 !important;
    align-vertical: middle;
}
#modal-dialog #models-top-bar #provider-filter,
#modal-dialog #models-top-bar #provider-filter:focus,
#modal-dialog #models-top-bar #provider-filter.-focus,
#modal-dialog #models-top-bar #provider-search,
#modal-dialog #models-top-bar #provider-search:focus,
#modal-dialog #models-top-bar #provider-search.-focus {
    width: 1fr;
    height: 1;
    min-height: 1;
    max-height: 1;
    margin: 0;
    padding: 0;
    background: #0d1117 !important;
    background-tint: transparent !important;
    color: #e6edf3;
    border: none !important;
    outline: none !important;
}
#modal-dialog.models-oc-dialog #modal-esc {
    width: auto;
    height: 1;
    margin-left: 2;
    color: #6e7681;
}
#modal-dialog.models-oc-dialog #modal-list {
    width: 100%;
    height: 1fr;
    max-height: 100%;
    background: #0d1117 !important;
    border: none;
    padding: 0;
    margin: 0;
    scrollbar-size-vertical: 0 !important;
    scrollbar-size-horizontal: 0 !important;
}
#modal-dialog.models-oc-dialog OptionList > .option-list--option-highlighted {
    background: #253449;
    color: #ffffff;
}
#modal-dialog.models-oc-dialog #models-provider-actions {
    width: 100%;
    height: 1;
    margin: 0;
    align-vertical: middle;
    display: none;
}
#modal-dialog.models-oc-dialog .models-action-btn {
    width: 1fr;
    height: 1;
    padding: 0 1;
    margin-right: 0;
    content-align: center middle;
    background: #21262d;
    color: #e6edf3;
    text-style: bold;
}
#modal-dialog.models-oc-dialog #btn-models-add-model {
    margin-right: 1;
}
#modal-dialog.models-oc-dialog .models-action-btn:hover {
    background: #30363d;
    color: #ffffff;
}
#modal-dialog.models-oc-dialog #models-edit-title {
    width: 1fr;
    height: 1;
    color: #e6edf3;
    text-style: bold;
    display: none;
}
#modal-dialog.models-oc-dialog #btn-models-save-orch {
    background: #1b3826;
    color: #7ee787;
}
#modal-dialog.models-oc-dialog #btn-models-save-orch:hover {
    background: #234730;
    color: #ffffff;
}
#modal-dialog.models-oc-dialog #btn-models-save-orch.disabled-btn {
    background: #161b22;
    color: #6e7681;
}
#modal-dialog.models-oc-dialog #btn-models-save-orch.disabled-btn:hover {
    background: #161b22;
    color: #6e7681;
}
#modal-dialog.models-oc-dialog #modal-footer {
    width: 100%;
    height: 2;
    margin: 0;
    padding: 0;
    border: none;
    border-top: solid #21262d;
    color: #6e7681;
}
#modal-dialog.models-oc-dialog #models-footer-text {
    width: 1fr;
    height: 1;
    color: #6e7681;
}
"""


_PROVIDERS_FOOTER_HINT = (
    "[#8b949e]Ctrl+A[/] [#6e7681]Add Provider[/]   "
    "[#8b949e]Ctrl+O[/] [#6e7681]Orchestrator[/]   "
    "[#8b949e]Ctrl+R[/] [#6e7681]Refresh[/]"
)
_MODELS_API_FOOTER_HINT = "[#8b949e]F5[/] [#6e7681]Refresh[/]"
_MODELS_LOCAL_FOOTER_HINT = _MODELS_API_FOOTER_HINT


def _age_text(when: float) -> str:
    """How old an answer is, in words a person would use."""
    if not when:
        return "never"
    seconds = max(0, int(time.time() - when))
    if seconds < 3600:
        return f"{max(1, seconds // 60)}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    return f"{seconds // 86400}d ago"


def _unusable_note(model: Dict[str, Any]) -> str:
    badge = str(model.get("badge") or "")
    for part in badge.split(" · "):
        if part.upper().startswith("UNUSABLE"):
            return part
    return ""


class OrchestratorNameModal(ModalScreen[Optional[str]]):
    """Stacked modal to enter an optional custom name for an Orchestrator preset."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", priority=True),
        Binding("enter", "save", "Save", priority=True),
    ]

    DEFAULT_CSS = """
    OrchestratorNameModal #modal-dialog {
        width: 60;
        max-width: 90%;
        height: auto;
    }
    OrchestratorNameModal #orch-name-input,
    OrchestratorNameModal #orch-name-input:focus,
    OrchestratorNameModal #orch-name-input.-focus {
        width: 100%;
        height: 1;
        min-height: 1;
        background: #0d1117;
        background-tint: transparent;
        color: #e6edf3;
        border: none !important;
        padding: 0;
        margin: 0 0 1 0;
    }
    OrchestratorNameModal #orch-name-input .input--cursor {
        background: #ffffff;
        color: #0d1117;
    }
    OrchestratorNameModal #orch-name-save-btn {
        width: 100%;
        height: 1;
        min-height: 1;
        background: #1b3826;
        color: #7ee787;
        border: none !important;
        text-style: bold;
    }
    OrchestratorNameModal #orch-name-save-btn:hover,
    OrchestratorNameModal #orch-name-save-btn:focus {
        background: #234730;
        color: #ffffff;
        border: none !important;
    }
    """

    def __init__(self, current_name: str = "", **kwargs):
        super().__init__(**kwargs)
        self.current_name = current_name

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog"):
            with Horizontal(id="modal-header"):
                yield Static("Configuration Name", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield Input(value=self.current_name, placeholder="Leave empty for auto (e.g. Orchestrator 1)...", id="orch-name-input")
            yield Button("Save", id="orch-name-save-btn")

    def on_mount(self) -> None:
        inp = self.query_one("#orch-name-input", Input)
        inp.focus()
        try:
            inp.cursor_position = len(inp.value)
        except Exception:
            pass

    @on(Input.Submitted, "#orch-name-input")
    def on_submitted(self) -> None:
        self.action_save()

    @on(Button.Pressed, "#orch-name-save-btn")
    def on_save_pressed(self) -> None:
        self.action_save()

    def action_save(self) -> None:
        val = " ".join(self.query_one("#orch-name-input", Input).value.strip().split())
        self.dismiss(val)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ModelSearchInput(Input):
    """Search box that passes up/down/enter/shortcut navigation directly to the modal."""

    def on_key(self, event: events.Key) -> None:
        screen = self.screen
        if event.key == "ctrl+a":
            event.prevent_default()
            event.stop()
            action_add = getattr(screen, "action_add_item", None)
            if action_add:
                action_add()
            return
        if event.key == "ctrl+o":
            event.prevent_default()
            event.stop()
            action_orch = getattr(screen, "action_open_orchestrator", None)
            if action_orch:
                action_orch()
            return
        if getattr(screen, "_view", "") == "orchestrator":
            if event.key == "ctrl+n":
                event.prevent_default()
                event.stop()
                getattr(screen, "action_new_orchestrator_preset", lambda: None)()
                return
            if event.key == "ctrl+e":
                event.prevent_default()
                event.stop()
                getattr(screen, "action_edit_orchestrator_preset", lambda: None)()
                return
            if event.key == "delete":
                event.prevent_default()
                event.stop()
                getattr(screen, "action_delete_orchestrator_preset", lambda: None)()
                return

        if not hasattr(screen, "action_cursor_down"):
            return

        if event.key == "down":
            event.prevent_default()
            event.stop()
            screen.action_cursor_down()
        elif event.key == "up":
            event.prevent_default()
            event.stop()
            screen.action_cursor_up()
        elif event.key == "enter":
            event.prevent_default()
            event.stop()
            action = getattr(screen, "action_activate", None)
            if action:
                action()


class ModelSelectModal(ModalScreen[Tuple[str, str]]):
    """Single-modal provider and model picker in OpenCode style."""

    DEFAULT_CSS = "ModelSelectModal { align: center middle; background: rgba(0, 0, 0, 0.88); }\n" + _OPENCODE_MODAL_CSS

    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("enter", "activate", "Open / Select"),
        Binding("up", "cursor_up", "Up", show=False),
        Binding("down", "cursor_down", "Down", show=False),
        Binding("ctrl+a", "add_item", "Add Provider / Model", priority=True),
        Binding("ctrl+o", "open_orchestrator", "Orchestrator", priority=True),
        Binding("ctrl+n", "new_orchestrator_preset", "New", show=False),
        Binding("ctrl+e", "edit_orchestrator_preset", "Edit", show=False),
        Binding("ctrl+s", "save_orchestrator_preset", "Save", show=False),
        Binding("delete", "delete_orchestrator_preset", "Delete", show=False),
        Binding("ctrl+d", "configure_key", "Set API Key"),
        Binding("ctrl+r", "refresh_all", "Refresh"),
        Binding("f5", "refresh_all", "Refresh", show=False),
    ]

    def __init__(self, current_provider: str = "", current_model: str = "", **kwargs):
        super().__init__(**kwargs)
        self.current_provider = current_provider
        self.current_model = current_model
        self.settings = get_settings()

        self.provider_models: Dict[str, List[Dict[str, Any]]] = {}
        self.fetching_providers: set = set()
        self.failed_providers: set = set()
        self.fetched_at: Dict[str, float] = {}
        self.filtered_items: List[str] = []
        self._model_items: List[Tuple[str, Dict[str, Any]]] = []
        self._orch_items: List[str] = []
        self._orch_draft: Optional[Dict[str, Any]] = None
        self._view: str = "providers"
        self._pick_role: Optional[str] = None
        self._selected_provider: str = ""
        self._last_provider_id: str = current_provider
        self._switching_view: bool = False
        self._spinner_idx = 0
        self._spinner_timer = None
        self._auto_refresh_timer = None

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog", classes="models-oc-dialog"):
            with Horizontal(id="models-top-bar"):
                yield ModelSearchInput(placeholder="Search providers", id="provider-filter")
                yield Static("", id="models-edit-title")
                yield Static("[#6e7681]esc[/]", id="modal-esc")

            yield OptionList(id="modal-list")

            with Horizontal(id="models-provider-actions"):
                yield Static("Add Model", id="btn-models-add-model", classes="models-action-btn")
                yield Static("Add API Key", id="btn-models-api-key", classes="models-action-btn")
                yield Static("Add Configuration", id="btn-models-add-orch", classes="models-action-btn")
                yield Static("Save", id="btn-models-save-orch", classes="models-action-btn")

            with Horizontal(id="modal-footer"):
                yield Static(_PROVIDERS_FOOTER_HINT, id="models-footer-text")

    def on_mount(self) -> None:
        prefetched = getattr(self.app, "_prefetched_provider_models", None)
        prefetched_at = getattr(self.app, "_prefetched_at", None)
        if isinstance(prefetched, dict):
            self.provider_models.update(prefetched)
        if isinstance(prefetched_at, dict):
            self.fetched_at.update(prefetched_at)
        self.rebuild()
        try:
            self.query_one("#provider-filter", ModelSearchInput).focus()
        except Exception:
            self.query_one("#modal-list", OptionList).focus()
        self.refresh_all()
        self._spinner_timer = self.set_interval(SPINNER_INTERVAL, self._tick_spinner)
        self._auto_refresh_timer = self.set_interval(10.0, self._auto_refresh_local_providers)

    def _auto_refresh_local_providers(self) -> None:
        for pid in ("local_gguf", "localllmapi", "ollama"):
            if pid in PROVIDERS_CATALOG and pid not in self.fetching_providers:
                self.fetch_provider_models(pid, self.settings.get_api_key(pid), silent=True)

    # ------------------------------------------------------------- rendering

    def _render_provider_row(self, pid: str, pinfo: Any) -> Text:
        is_active = pid == self.current_provider
        loading = pid in self.fetching_providers

        text = Text()
        if loading:
            text.append(self._spinner_for(pid) + " ", style="#58a6ff")
        elif is_active:
            text.append("• ", style="bold #58a6ff")
        else:
            text.append("  ")

        if pid == TOP_PROVIDER:
            text.append(f"{pinfo.name}", style="bold #58a6ff")
        else:
            text.append(f"{pinfo.name}", style="bold white" if is_active else "#e6edf3")

        if not loading:
            state, state_style = self._state_text(pid)
            if state:
                text.append(f"  {state}", style=state_style)
        return text

    def _tick_spinner(self) -> None:
        if not self.fetching_providers:
            return
        self._spinner_idx = (self._spinner_idx + 1) % len(SPINNER_FRAMES)
        try:
            if self._view in ("orchestrator", "orchestrator_edit"):
                return
            ol = self.query_one("#modal-list", OptionList)
            if self._view == "models":
                if self._selected_provider in self.fetching_providers:
                    spin = Text()
                    spin.append("  " + SPINNER_FRAMES[self._spinner_idx], style="#58a6ff")
                    spin.append(" loading", style="dim #58a6ff")
                    try:
                        ol.replace_option_prompt("row_loading", spin)
                    except Exception:
                        pass
                return
            for pid in self.fetching_providers:
                pinfo = PROVIDERS_CATALOG.get(pid)
                if pinfo:
                    try:
                        ol.replace_option_prompt(f"prov_{pid}", self._render_provider_row(pid, pinfo))
                    except Exception:
                        pass
        except Exception:
            self.rebuild()

    def _spinner_for(self, pid: str) -> str:
        return SPINNER_FRAMES[self._spinner_idx]

    # ------------------------------------------------------------- fetching

    def refresh_all(self) -> None:
        custom_provs = self.settings.get_custom_providers()
        for pid in PROVIDERS_CATALOG:
            key = self.settings.get_api_key(pid)
            if key or pid in KEYLESS or pid in ("localllmapi", "opencode") or pid in custom_provs:
                self.fetch_provider_models(pid, key)

    def _fetch_one(self, pid: str) -> None:
        self.fetch_provider_models(pid, self.settings.get_api_key(pid))

    def _safe_call(self, app_ref: Any, fn: Any, *args: Any) -> None:
        try:
            if app_ref is not None and self.is_mounted:
                app_ref.call_from_thread(fn, *args)
        except Exception:
            pass

    @work(thread=True)
    def fetch_provider_models(self, pid: str, api_key: str, silent: bool = False) -> None:
        try:
            app_ref = self.app
        except Exception:
            app_ref = None
        if not silent:
            self.fetching_providers.add(pid)
            self.failed_providers.discard(pid)
            self._safe_call(app_ref, self.rebuild)

        try:
            models = fetch_remote_models(pid, api_key)
        except Exception:
            models = []
        finally:
            self.fetching_providers.discard(pid)

        custom_list = self.settings.get_custom_models(pid)
        known = {str(m.get("id")) for m in models}
        for cm in custom_list:
            if cm not in known:
                models.append({
                    "id": cm,
                    "name": cm,
                    "badge": "custom",
                    "thinking": has_reasoning(pid, cm) or False,
                })

        prev_ids = [str(m.get("id")) for m in self.provider_models.get(pid, [])]
        new_ids = [str(m.get("id")) for m in models]
        self.provider_models[pid] = models
        self.fetched_at[pid] = time.time()
        try:
            if app_ref is not None:
                app_cache = getattr(app_ref, "_prefetched_provider_models", None)
                if isinstance(app_cache, dict):
                    app_cache[pid] = models
                app_stamps = getattr(app_ref, "_prefetched_at", None)
                if isinstance(app_stamps, dict):
                    app_stamps[pid] = self.fetched_at[pid]
        except Exception:
            pass
        if not models:
            self.failed_providers.add(pid)
        else:
            self.failed_providers.discard(pid)
        if not silent or prev_ids != new_ids:
            self._safe_call(app_ref, self.rebuild)

    def refresh_catalog(self) -> None:
        self.fetch_catalog_from_thread()

    @work(thread=True)
    def fetch_catalog_from_thread(self) -> None:
        try:
            MC.refresh()
        except Exception:
            pass
        self.app.call_from_thread(self.rebuild)

    def _merged_models_for(self, pid: str) -> List[Dict[str, Any]]:
        """Combine remote/prefetched models with user-saved custom models for `pid`."""
        base = list(self.provider_models.get(pid, []))
        known = {str(m.get("id")) for m in base if m.get("id")}
        custom_entries: List[Dict[str, Any]] = []
        for cm in self.settings.get_custom_models(pid):
            cid = str(cm or "").strip()
            if cid and cid not in known:
                known.add(cid)
                custom_entries.append({
                    "id": cid,
                    "name": cid,
                    "badge": "custom",
                    "thinking": has_reasoning(pid, cid) or False,
                })
        return custom_entries + base

    def _state_text(self, pid: str) -> Tuple[str, str]:
        if pid in self.fetching_providers:
            return ("loading", "dim #58a6ff")

        merged = self._merged_models_for(pid)
        count = len(merged)
        key = self.settings.get_api_key(pid)
        from_catalog = count > 0 and all(
            m.get("from_catalog") for m in merged
        )

        if count:
            parts = [f"{count} models"]
            if from_catalog:
                parts.append("catalog")
            elif pid in LOCAL_PROVIDERS or pid == "localllmapi":
                parts.append("local")
            elif key:
                parts.append("key set")
            elif pid not in KEYLESS:
                parts.append("no key")
            when = self.fetched_at.get(pid)
            if when and (time.time() - when) > 300:
                parts.append(_age_text(when))
            return (" · ".join(parts), "dim #7ee787")

        if pid == "huggingface":
            return ("add model", "dim #6e7681")
        if not key and pid not in KEYLESS:
            return ("no key", "dim #6e7681")
        if pid in self.failed_providers:
            return ("no answer", "dim #d29922")
        return ("", "dim #6e7681")

    def _search_term(self) -> str:
        try:
            return self.query_one("#provider-filter", ModelSearchInput).value.strip().lower()
        except Exception:
            return ""

    # ------------------------------------------------------------- view switch

    def _switch_view(self, view: str, provider_id: str = "") -> None:
        self._switching_view = True
        try:
            self._view = view
            inp = self.query_one("#provider-filter", ModelSearchInput)
            edit_title = self.query_one("#models-edit-title", Static)
            footer = self.query_one("#modal-footer")
            if view == "models":
                self._selected_provider = provider_id
                self._last_provider_id = provider_id
                pinfo = PROVIDERS_CATALOG.get(provider_id)
                pname = pinfo.name if pinfo else provider_id
                inp.styles.display = "block"
                edit_title.styles.display = "none"
                footer.styles.display = "block"
                inp.value = ""
                if self._pick_role:
                    inp.placeholder = f"Search {pname} model for {self._pick_role.capitalize()}..."
                    footer_txt = (
                        f"[#58a6ff]Picking {self._pick_role.capitalize()}[/]   "
                        f"[#8b949e]F5[/] [#6e7681]Refresh[/]   "
                        f"[#8b949e]Esc[/] [#6e7681]Back[/]"
                    )
                else:
                    inp.placeholder = f"Search {pname} models"
                    footer_txt = (
                        _MODELS_LOCAL_FOOTER_HINT
                        if provider_id in LOCAL_PROVIDERS
                        else _MODELS_API_FOOTER_HINT
                    )
                self.query_one("#models-footer-text", Static).update(footer_txt)
                self.query_one("#models-provider-actions").styles.display = "block"
                self.query_one("#btn-models-add-model").styles.display = "block"
                self.query_one("#btn-models-api-key").styles.display = "block"
                self.query_one("#btn-models-add-orch").styles.display = "none"
                self.query_one("#btn-models-save-orch").styles.display = "none"
            elif view == "orchestrator":
                self._selected_provider = ""
                self._pick_role = None
                inp.styles.display = "block"
                edit_title.styles.display = "none"
                footer.styles.display = "block"
                inp.value = ""
                inp.placeholder = "Search Orchestrator configurations..."
                self.query_one("#models-footer-text", Static).update(
                    "[#8b949e]Ctrl+N[/] [#6e7681]New[/]   [#8b949e]Ctrl+E[/] [#6e7681]Edit[/]   [#8b949e]Del[/] [#6e7681]Delete[/]   [#8b949e]Esc[/] [#6e7681]Back[/]"
                )
                self.query_one("#models-provider-actions").styles.display = "block"
                self.query_one("#btn-models-add-model").styles.display = "none"
                self.query_one("#btn-models-api-key").styles.display = "none"
                self.query_one("#btn-models-add-orch").styles.display = "block"
                self.query_one("#btn-models-save-orch").styles.display = "none"
            elif view == "orchestrator_edit":
                self._selected_provider = ""
                self._pick_role = None
                inp.styles.display = "none"
                is_editing = bool((self._orch_draft or {}).get("id"))
                edit_title.update("Edit Configuration" if is_editing else "New Configuration")
                edit_title.styles.display = "block"
                footer.styles.display = "none"
                self.query_one("#models-provider-actions").styles.display = "block"
                self.query_one("#btn-models-add-model").styles.display = "none"
                self.query_one("#btn-models-api-key").styles.display = "none"
                self.query_one("#btn-models-add-orch").styles.display = "none"
                self.query_one("#btn-models-save-orch").styles.display = "block"
            else:
                self._selected_provider = ""
                inp.styles.display = "block"
                edit_title.styles.display = "none"
                footer.styles.display = "block"
                inp.value = ""
                if self._pick_role:
                    inp.placeholder = f"Pick {self._pick_role.capitalize()} provider..."
                    self.query_one("#models-footer-text", Static).update(
                        f"[#58a6ff]Picking {self._pick_role.capitalize()}[/]   "
                        f"[#8b949e]Ctrl+R[/] [#6e7681]Refresh[/]   "
                        f"[#8b949e]Esc[/] [#6e7681]Back to editor[/]"
                    )
                else:
                    inp.placeholder = "Search providers"
                    self.query_one("#models-footer-text", Static).update(_PROVIDERS_FOOTER_HINT)
                self.query_one("#models-provider-actions").styles.display = "none"
        finally:
            self._switching_view = False

        self.rebuild()
        try:
            if view == "orchestrator_edit":
                self.query_one("#modal-list", OptionList).focus()
            else:
                self.query_one("#provider-filter", ModelSearchInput).focus()
        except Exception:
            pass
        if view == "models" and provider_id:
            if provider_id not in self.fetching_providers and not self.provider_models.get(provider_id):
                self._fetch_one(provider_id)

    def _is_free(self, item: Dict[str, Any]) -> bool:
        i_id = str(item.get("id") or "").lower()
        i_name = str(item.get("name") or "").lower()
        i_badge = str(item.get("badge") or "").lower()
        return any("free" in s for s in (i_id, i_name, i_badge))

    def rebuild(self) -> None:
        if self._view == "models":
            self._rebuild_models()
        elif self._view == "orchestrator":
            self._rebuild_orchestrator()
        elif self._view == "orchestrator_edit":
            self._rebuild_orchestrator_edit()
        else:
            self._rebuild_providers()

    def _render_orchestrator_provider_row(self) -> Text:
        presets = self.settings.get_orchestrator_presets()
        is_active = self.current_provider == "orchestrator"
        t = Text(no_wrap=True, overflow="ellipsis")
        t.append("• " if is_active else "  ", style="bold #58a6ff" if is_active else "")
        t.append("Orchestrator", style="bold #58a6ff" if is_active else "bold #e6edf3")
        if presets:
            cnt = len(presets)
            lbl = "1 config" if cnt == 1 else f"{cnt} configs"
            t.append(f"  {lbl}", style="dim #7ee787" if is_active else "dim #6e7681")
        else:
            t.append("  add configuration", style="dim #6e7681")
        return t

    def _rebuild_orchestrator(self) -> None:
        term = self._search_term()
        presets = self.settings.get_orchestrator_presets()
        shown = [
            p for p in presets
            if not term
            or term in str(p.get("name") or "").lower()
            or term in str(p.get("planner_model") or "").lower()
            or term in str(p.get("coder_model") or "").lower()
        ]
        ol = self.query_one("#modal-list", OptionList)
        prev = ol.highlighted
        ol.clear_options()
        self._orch_items.clear()

        ol.add_option(Option(Text("  Orchestrator Configurations", style="dim #8b949e"), id="__orch_hdr__", disabled=True))
        self._orch_items.append("")

        if not shown:
            msg = "  No matching configurations." if term else "  No Orchestrator configurations yet."
            ol.add_option(Option(Text(msg, style="dim #6e7681"), id="__orch_empty__", disabled=True))
            self._orch_items.append("")
        else:
            for p in shown:
                pid = str(p.get("id") or "")
                pname = str(p.get("name") or pid)
                p_mod = str(p.get("planner_model") or "")
                c_mod = str(p.get("coder_model") or "")
                is_active = (self.current_provider == "orchestrator") and (self.current_model == pid)
                t = Text(no_wrap=True, overflow="ellipsis")
                t.append("• " if is_active else "  ", style="bold #58a6ff" if is_active else "")
                sn = pname if len(pname) <= 24 else pname[:21] + "..."
                sp = p_mod if len(p_mod) <= 18 else p_mod[:15] + "..."
                sc = c_mod if len(c_mod) <= 18 else c_mod[:15] + "..."
                t.append(sn, style="bold #58a6ff" if is_active else "#e6edf3")
                t.append(f"  {sp} → {sc}", style="dim #6e7681")
                ol.add_option(Option(t, id=f"orch_use::{pid}"))
                self._orch_items.append(f"orch_use::{pid}")

        if prev is not None and 0 <= prev < len(self._orch_items) and self._orch_items[prev]:
            ol.highlighted = prev
        else:
            for i, oid in enumerate(self._orch_items):
                if oid:
                    ol.highlighted = i
                    break

    def _rebuild_orchestrator_edit(self) -> None:
        draft = self._orch_draft or {}
        d_name = str(draft.get("name") or "").strip()
        p_prov = str(draft.get("planner_provider") or "").strip()
        p_mod = str(draft.get("planner_model") or "").strip()
        c_prov = str(draft.get("coder_provider") or "").strip()
        c_mod = str(draft.get("coder_model") or "").strip()
        ready = bool(p_mod and c_mod)

        ol = self.query_one("#modal-list", OptionList)
        prev = ol.highlighted
        ol.clear_options()
        self._orch_items.clear()

        r_name = Text(no_wrap=True, overflow="ellipsis")
        r_name.append(f"  {'Name':<12}", style="#8b949e")
        if d_name:
            r_name.append(d_name, style="bold #e6edf3")
        else:
            r_name.append(f"auto ({self.settings.next_orchestrator_name()})", style="dim #6e7681")
        ol.add_option(Option(r_name, id="orch_edit_name"))
        self._orch_items.append("orch_edit_name")

        def _fmt_role(role_label: str, r_prov: str, r_mod: str, hint_color: str) -> Text:
            rt = Text(no_wrap=True, overflow="ellipsis")
            rt.append(f"  {role_label:<12}", style="#8b949e")
            if r_mod:
                pname = PROVIDERS_CATALOG[r_prov].name if r_prov in PROVIDERS_CATALOG else r_prov
                rt.append(r_mod, style=f"bold {hint_color}")
                if pname:
                    rt.append(f"  {pname}", style="dim #6e7681")
            else:
                rt.append("Select model...", style="dim #6e7681")
            return rt

        ol.add_option(Option(_fmt_role("Planner", p_prov, p_mod, "#58a6ff"), id="orch_edit_planner"))
        self._orch_items.append("orch_edit_planner")

        ol.add_option(Option(_fmt_role("Coder", c_prov, c_mod, "#7ee787"), id="orch_edit_coder"))
        self._orch_items.append("orch_edit_coder")

        if p_prov == "local_gguf" and c_prov == "local_gguf" and p_mod and c_mod and p_mod != c_mod:
            ol.add_option(Option(Text("", style="dim"), id="__oed_sp__", disabled=True))
            self._orch_items.append("")
            ol.add_option(Option(Text("  Note: switching between two local GGUF models reloads RAM/VRAM.", style="dim #d29922"), id="__oed_note__", disabled=True))
            self._orch_items.append("")

        try:
            save_btn = self.query_one("#btn-models-save-orch", Static)
            if ready:
                save_btn.remove_class("disabled-btn")
            else:
                save_btn.add_class("disabled-btn")
        except Exception:
            pass

        if prev is not None and 0 <= prev < len(self._orch_items) and self._orch_items[prev]:
            ol.highlighted = prev
        else:
            ol.highlighted = 1 if not p_mod else 2

    def _get_recent_models(self, limit: int = 3) -> List[Tuple[str, str]]:
        """Return up to `limit` most recently used (provider_id, model_id) pairs."""
        prefs = self.settings.config.get("model_selector") or {}
        raw_recent = prefs.get("recent") if isinstance(prefs, dict) else []
        out: List[Tuple[str, str]] = []
        seen: set = set()
        if isinstance(raw_recent, list):
            for entry in raw_recent:
                s = str(entry or "").strip()
                if "::" not in s:
                    continue
                pid, mid = s.split("::", 1)
                pid, mid = pid.strip(), mid.strip()
                if (pid == "orchestrator" or pid in PROVIDERS_CATALOG) and mid and (pid, mid) not in seen:
                    seen.add((pid, mid))
                    out.append((pid, mid))
                    if len(out) >= limit:
                        return out
        if not out and self.current_provider and self.current_model and (self.current_provider in PROVIDERS_CATALOG or self.current_provider == "orchestrator"):
            out.append((self.current_provider, self.current_model))
        return out[:limit]

    def _render_recent_row(self, pid: str, mid: str) -> Text:
        is_active = (pid == self.current_provider) and (mid == self.current_model)
        if pid == "orchestrator":
            preset = self.settings.get_orchestrator_preset(mid)
            disp_name = str(preset.get("name") or mid) if preset else mid
            pname = "Orchestrator"
        else:
            disp_name = mid
            pinfo = PROVIDERS_CATALOG.get(pid)
            pname = pinfo.name if pinfo else pid
        text = Text()
        text.append("• " if is_active else "  ", style="bold #58a6ff" if is_active else "")
        text.append(disp_name, style="bold #58a6ff" if is_active else "#e6edf3")
        text.append(f"  {pname}", style="dim #6e7681")
        return text

    def _rebuild_providers(self) -> None:
        term = self._search_term()
        ol = self.query_one("#modal-list", OptionList)
        prev = ol.highlighted
        prev_pid = self.filtered_items[prev] if (prev is not None and 0 <= prev < len(self.filtered_items)) else ""
        if not prev_pid and self._last_provider_id:
            prev_pid = self._last_provider_id
        saved_scroll_y = getattr(ol, "scroll_y", 0)
        ol.clear_options()
        self.filtered_items.clear()

        recent_items = []
        for pid, mid in self._get_recent_models(limit=3):
            if pid == "orchestrator":
                preset = self.settings.get_orchestrator_preset(mid)
                if not preset:
                    continue
                pname = "orchestrator"
                search_lbl = str(preset.get("name") or mid).lower()
            else:
                pinfo = PROVIDERS_CATALOG.get(pid)
                pname = pinfo.name.lower() if pinfo else pid.lower()
                search_lbl = mid.lower()
            if term and term not in search_lbl and term not in mid.lower() and term not in pid.lower() and term not in pname:
                continue
            recent_items.append((pid, mid))

        local_items = []
        cloud_items = []
        for pid, pinfo in self._ordered_providers():
            if term and term not in pid.lower() and term not in pinfo.name.lower():
                continue
            if pid in LOCAL_SECTION_ORDER:
                local_items.append((pid, pinfo))
            else:
                cloud_items.append((pid, pinfo))

        has_section = False

        def _insert_spacer(sp_id: str) -> None:
            if has_section:
                ol.add_option(Option(Text(""), id=sp_id, disabled=True))
                self.filtered_items.append("")

        if recent_items:
            _insert_spacer("__sp_recent__")
            ol.add_option(Option(Text("  Recent", style="dim #8b949e"), id="__grp_recent__", disabled=True))
            self.filtered_items.append("")
            for idx, (pid, mid) in enumerate(recent_items):
                ol.add_option(Option(self._render_recent_row(pid, mid), id=f"rec_{idx}"))
                self.filtered_items.append(f"recent::{pid}::{mid}")
            has_section = True

        if self._pick_role is None and (not term or any(term in kw for kw in ("orchestrator", "planner", "coder"))):
            _insert_spacer("__sp_orch__")
            ol.add_option(Option(Text("  Orchestrator", style="dim #8b949e"), id="__grp_orch__", disabled=True))
            self.filtered_items.append("")
            ol.add_option(Option(self._render_orchestrator_provider_row(), id="prov___orchestrator__"))
            self.filtered_items.append("__orchestrator__")
            has_section = True

        def _add_group(title: str, rows: List[Tuple[str, Any]], grp_id: str) -> None:
            nonlocal has_section
            if not rows:
                return
            _insert_spacer(f"__sp_{grp_id}__")
            hdr = Text(f"  {title}", style="dim #8b949e")
            ol.add_option(Option(hdr, id=grp_id, disabled=True))
            self.filtered_items.append("")
            for pid, pinfo in rows:
                ol.add_option(Option(self._render_provider_row(pid, pinfo), id=f"prov_{pid}"))
                self.filtered_items.append(pid)
            has_section = True

        _add_group("Local", local_items, "__grp_local__")
        _add_group("Providers", cloud_items, "__grp_cloud__")

        if not self.filtered_items:
            ol.add_option(Option(Text("  No matching providers", style="dim #6e7681"), id="__empty__", disabled=True))
            self.filtered_items.append("")

        target_idx = None
        if prev_pid and prev_pid in self.filtered_items:
            target_idx = self.filtered_items.index(prev_pid)
        else:
            for idx, item_pid in enumerate(self.filtered_items):
                if item_pid:
                    target_idx = idx
                    break
        if target_idx is not None:
            ol.highlighted = target_idx

        if saved_scroll_y > 0:
            try:
                ol.scroll_to(y=saved_scroll_y, animate=False, immediate=True)
            except Exception:
                pass

    def _rebuild_models(self) -> None:
        pid = self._selected_provider
        pinfo = PROVIDERS_CATALOG.get(pid)
        pname = pinfo.name if pinfo else pid
        term = self._search_term()
        ol = self.query_one("#modal-list", OptionList)
        prev = ol.highlighted
        saved_scroll_y = getattr(ol, "scroll_y", 0)
        ol.clear_options()
        self._model_items.clear()

        ol.add_option(Option(Text(f"  {pname}", style="dim #8b949e"), id="__grp_prov__", disabled=True))
        self._model_items.append(("hint", {}))

        models = self._merged_models_for(pid)
        shown = [
            m for m in models
            if not term
            or term in str(m.get("id", "")).lower()
            or term in str(m.get("name", "")).lower()
        ]
        shown.sort(key=lambda m: (0 if m.get("badge") == "custom" else (1 if self._is_free(m) else 2), str(m.get("id") or m.get("name") or "").lower()))

        fetching = pid in self.fetching_providers
        if shown:
            for m in shown:
                self._add_model_row(ol, m)
            if fetching:
                spin = Text()
                spin.append("  " + SPINNER_FRAMES[self._spinner_idx], style="#58a6ff")
                spin.append(" loading more...", style="dim #58a6ff")
                ol.add_option(Option(spin, id="row_loading", disabled=True))
                self._model_items.append(("hint", {}))
        elif fetching:
            spin = Text()
            spin.append("  " + SPINNER_FRAMES[self._spinner_idx], style="#58a6ff")
            spin.append(" loading", style="dim #58a6ff")
            ol.add_option(Option(spin, id="row_loading", disabled=True))
            self._model_items.append(("hint", {}))
        else:
            ol.add_option(Option(Text(f"  {self._empty_model_hint(pid)}", style="dim #6e7681"), id="row_empty", disabled=True))
            self._model_items.append(("hint", {}))

        if prev is not None and 0 <= prev < len(self._model_items) and self._model_items[prev][0] != "hint":
            ol.highlighted = prev
        else:
            for idx, (kind, _) in enumerate(self._model_items):
                if kind != "hint":
                    ol.highlighted = idx
                    break

        if saved_scroll_y > 0:
            try:
                ol.scroll_to(y=saved_scroll_y, animate=False, immediate=True)
            except Exception:
                pass

    def _empty_model_hint(self, pid: str) -> str:
        if pid == "huggingface":
            return "This provider publishes no list. Add the model by name below."
        if pid in LOCAL_PROVIDERS:
            return "Nothing found on this machine."
        if not self.settings.get_api_key(pid) and pid not in KEYLESS:
            return "No API key set (optional). Ctrl+D adds one, F5 refreshes."
        if pid in self.failed_providers:
            when = _age_text(self.fetched_at.get(pid, 0.0)) if self.fetched_at.get(pid) else ""
            return f"No answer from the provider{f' ({when})' if when else ''}."
        return "Nothing matches that search."

    def _add_model_row(self, ol: OptionList, m: Dict[str, Any]) -> None:
        mid = str(m.get("id") or m.get("name") or "")
        is_active = (self._selected_provider == self.current_provider) and (mid == self.current_model)

        text = Text()
        text.append("• " if is_active else "  ", style="bold #58a6ff" if is_active else "")
        text.append(mid, style="bold #58a6ff" if is_active else "#e6edf3")

        if self._is_free(m):
            text.append("  free", style="#7ee787")

        unusable = _unusable_note(m)
        if unusable:
            text.append("  unusable", style="bold #f85149")

        ol.add_option(Option(text, id=f"mod_{mid}"))
        self._model_items.append(("model", m))

    def _ordered_providers(self):
        pinned_ids = [pid for pid in LOCAL_SECTION_ORDER if pid in PROVIDERS_CATALOG]
        pinned = [(pid, PROVIDERS_CATALOG[pid]) for pid in pinned_ids]
        rest = sorted(
            ((pid, info) for pid, info in PROVIDERS_CATALOG.items() if pid not in LOCAL_SECTION_ORDER),
            key=lambda kv: kv[1].name.lower(),
        )
        return pinned + rest

    def _current_provider_id(self) -> str:
        ol = self.query_one("#modal-list", OptionList)
        if ol.highlighted is None or ol.highlighted >= len(self.filtered_items):
            return ""
        return self.filtered_items[ol.highlighted]

    def _current_model_item(self) -> Tuple[str, Dict[str, Any]]:
        ol = self.query_one("#modal-list", OptionList)
        if ol.highlighted is None or ol.highlighted >= len(self._model_items):
            return ("hint", {})
        return self._model_items[ol.highlighted]

    # ------------------------------------------------------------- actions

    def action_cursor_up(self) -> None:
        self.query_one("#modal-list", OptionList).action_cursor_up()

    def action_cursor_down(self) -> None:
        self.query_one("#modal-list", OptionList).action_cursor_down()

    def _flash_edit_hint(self, message: str, seconds: float = 2.5) -> None:
        """Show a short inline warning in the edit header (no toast overlay)."""
        try:
            title = self.query_one("#models-edit-title", Static)
        except Exception:
            return
        base_text = "Edit Configuration" if bool((self._orch_draft or {}).get("id")) else "New Configuration"
        title.update(f"[#d29922]{message}[/]")
        seq = getattr(self, "_edit_hint_seq", 0) + 1
        self._edit_hint_seq = seq

        def _restore() -> None:
            if seq != getattr(self, "_edit_hint_seq", 0):
                return
            if getattr(self, "_view", "") != "orchestrator_edit":
                return
            try:
                title.update(base_text)
            except Exception:
                pass

        try:
            self.set_timer(seconds, _restore)
        except Exception:
            pass

    def _select_model(self, provider_id: str, model_id: str) -> None:
        if self._pick_role in ("planner", "coder"):
            role = self._pick_role
            if self._orch_draft is None:
                self._orch_draft = {"id": "", "name": "", "planner_provider": "", "planner_model": "", "coder_provider": "", "coder_model": ""}
            self._orch_draft[f"{role}_provider"] = provider_id
            self._orch_draft[f"{role}_model"] = model_id
            self._pick_role = None
            self._switch_view("orchestrator_edit")
            return
        self.dismiss((provider_id, model_id))

    def action_open_orchestrator(self) -> None:
        self._pick_role = None
        self._switch_view("orchestrator")

    def action_new_orchestrator_preset(self) -> None:
        if self._view != "orchestrator":
            return
        self._orch_draft = {
            "id": "",
            "name": "",
            "planner_provider": "",
            "planner_model": "",
            "coder_provider": "",
            "coder_model": "",
        }
        self._switch_view("orchestrator_edit")

    def _highlighted_orch_item(self) -> str:
        ol = self.query_one("#modal-list", OptionList)
        idx = ol.highlighted
        if idx is None or not (0 <= idx < len(self._orch_items)):
            return ""
        return self._orch_items[idx]

    def action_edit_orchestrator_preset(self) -> None:
        if self._view != "orchestrator":
            return
        act = self._highlighted_orch_item()
        if not act.startswith("orch_use::"):
            return
        pid = act.split("::", 1)[1]
        preset = self.settings.get_orchestrator_preset(pid)
        if not preset:
            return
        self._orch_draft = dict(preset)
        self._switch_view("orchestrator_edit")

    def action_delete_orchestrator_preset(self) -> None:
        if self._view != "orchestrator":
            return
        act = self._highlighted_orch_item()
        if not act.startswith("orch_use::"):
            return
        pid = act.split("::", 1)[1]
        if self.settings.delete_orchestrator_preset(pid):
            self.notify("Configuration deleted.", timeout=2.0)
            self._rebuild_orchestrator()

    def action_save_orchestrator_preset(self) -> None:
        if self._view != "orchestrator_edit":
            return
        draft = self._orch_draft or {}
        if not (str(draft.get("planner_model") or "").strip() and str(draft.get("coder_model") or "").strip()):
            self._flash_edit_hint("Select both Planner and Coder models first.")
            return
        saved = self.settings.save_orchestrator_preset(draft)
        self._orch_draft = None
        if getattr(self.app, "current_provider", "") == "orchestrator" and getattr(self.app, "current_model_id", "") == saved.get("id"):
            try:
                self.app.update_meta_bars()
            except Exception:
                pass
        self.notify(f"Saved Orchestrator: {saved.get('name', '')}", timeout=2.5)
        self._switch_view("orchestrator")
        try:
            ol = self.query_one("#modal-list", OptionList)
            target = f"orch_use::{saved['id']}"
            if target in self._orch_items:
                ol.highlighted = self._orch_items.index(target)
        except Exception:
            pass

    def action_activate(self) -> None:
        if self._view == "orchestrator":
            act = self._highlighted_orch_item()
            if act == "orch_new":
                self.action_new_orchestrator_preset()
            elif act.startswith("orch_use::"):
                pid = act.split("::", 1)[1]
                if pid:
                    self.dismiss(("orchestrator", pid))
            return
        if self._view == "orchestrator_edit":
            act = self._highlighted_orch_item()
            if act == "orch_edit_name":
                cur_n = str((self._orch_draft or {}).get("name") or "")
                def _on_named(val: Optional[str]) -> None:
                    if val is not None and self._orch_draft is not None:
                        self._orch_draft["name"] = val
                        self._rebuild_orchestrator_edit()
                self.app.push_screen(OrchestratorNameModal(cur_n), _on_named)
            elif act == "orch_edit_planner":
                self._pick_role = "planner"
                self._switch_view("providers")
            elif act == "orch_edit_coder":
                self._pick_role = "coder"
                self._switch_view("providers")
            return
        if self._view == "models":
            kind, data = self._current_model_item()
            if kind == "model":
                model_id = str(data.get("id") or "")
                if model_id:
                    self._select_model(self._selected_provider, model_id)
            elif kind == "add":
                self.action_add_item()
            return
        self.action_open_provider()

    def action_cancel(self) -> None:
        if self._view == "models":
            self._switch_view("providers")
            return
        if self._view == "orchestrator_edit":
            self._orch_draft = None
            self._switch_view("orchestrator")
            return
        if self._view == "orchestrator":
            self._switch_view("providers")
            return
        if self._view == "providers" and self._pick_role:
            self._pick_role = None
            self._switch_view("orchestrator_edit")
            return
        self.dismiss(("", ""))

    def _resolve_provider_id(self, raw_item: str) -> str:
        if raw_item.startswith("recent::"):
            parts = raw_item.split("::", 2)
            return parts[1] if len(parts) == 3 else ""
        if raw_item == "__orchestrator__":
            return ""
        return raw_item

    def action_open_provider(self) -> None:
        item = self._current_provider_id()
        if not item:
            return
        if item == "__orchestrator__":
            self._switch_view("orchestrator")
            return
        if item.startswith("recent::"):
            parts = item.split("::", 2)
            if len(parts) == 3 and parts[1] and parts[2]:
                self._select_model(parts[1], parts[2])
            return
        self._switch_view("models", item)

    def action_refresh_all(self) -> None:
        if self._view == "models" and self._selected_provider:
            self._fetch_one(self._selected_provider)
            return
        pid = self._resolve_provider_id(self._current_provider_id())
        if pid:
            self._fetch_one(pid)
        self.refresh_catalog()

    def action_add_item(self) -> None:
        if self._view == "models":
            self.action_add_model()
        elif self._view == "orchestrator":
            self.action_new_orchestrator_preset()
        else:
            self.action_add_provider()

    def action_add_provider(self) -> None:
        def on_provider_added(new_pid: Optional[str]) -> None:
            if new_pid:
                load_custom_providers()
                self._fetch_one(new_pid)
                self.notify(f"Provider {new_pid} added successfully!", timeout=3.0)
                self._switch_view("models", new_pid)

        self.app.push_screen(AddProviderModal(), on_provider_added)

    def action_add_model(self) -> None:
        pid = self._selected_provider
        if not pid:
            return
        if pid == "local_gguf":
            self.notify("Local models are files in the models folder.", timeout=3.0)
            return

        def on_model_added(model_name: Optional[str]) -> None:
            if not model_name:
                return
            clean = model_name.strip()
            if not clean:
                return
            self.settings.add_custom_model(pid, clean)
            new_entry = {
                "id": clean,
                "name": clean,
                "badge": "custom",
                "thinking": has_reasoning(pid, clean) or False,
                "levels": [],
            }
            lst = self.provider_models.setdefault(pid, [])
            if not any(m.get("id") == clean for m in lst):
                lst.append(new_entry)
            try:
                app_cache = getattr(self.app, "_prefetched_provider_models", None)
                if isinstance(app_cache, dict):
                    p_lst = app_cache.setdefault(pid, [])
                    if not any(m.get("id") == clean for m in p_lst):
                        p_lst.append(dict(new_entry))
            except Exception:
                pass
            self.rebuild()
            self._select_model(pid, clean)

        self.app.push_screen(AddModelModal(pid), on_model_added)

    def action_configure_key(self) -> None:
        pid = (
            self._selected_provider
            if self._view == "models"
            else self._resolve_provider_id(self._current_provider_id())
        )
        if not pid:
            return
        if pid in LOCAL_PROVIDERS:
            self.notify("Local providers need no key. They serve what is on this machine.", timeout=3.0)
            return

        def on_key_saved(saved: bool) -> None:
            if saved:
                self._fetch_one(pid)
                self.rebuild()
                pname = PROVIDERS_CATALOG[pid].name if pid in PROVIDERS_CATALOG else pid
                self.notify(f"API key for {pname} saved.", timeout=3.0)

        self.app.push_screen(ApiKeyModal(pid), on_key_saved)

    @on(Input.Changed, "#provider-filter")
    def on_filter_changed(self, event: Input.Changed) -> None:
        if not self._switching_view:
            self.rebuild()

    @on(OptionList.OptionSelected)
    def on_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.action_activate()

    def on_click(self, event) -> None:
        wid = getattr(getattr(event, "widget", None), "id", "")
        if wid == "modal-esc":
            self.action_cancel()
        elif wid == "btn-models-add-model":
            self.action_add_model()
        elif wid == "btn-models-api-key":
            self.action_configure_key()
        elif wid == "btn-models-add-orch":
            self.action_new_orchestrator_preset()
        elif wid == "btn-models-save-orch":
            self.action_save_orchestrator_preset()


# Kept for backwards compatibility if imported directly by external extensions.
class ModelListModal(ModelSelectModal):
    """Compatibility wrapper opening directly onto a single provider's models view."""

    def __init__(self, provider_id: str, current_model: str = "", **kwargs):
        super().__init__(current_provider=provider_id, current_model=current_model, **kwargs)
        self._init_provider = provider_id

    def on_mount(self) -> None:
        super().on_mount()
        self._switch_view("models", self._init_provider)
