import importlib.util
import subprocess
import sys
import threading
from typing import Dict, List, Optional

from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from ...core.settings import get_settings
from ...core.voice import (
    VOICE_MODEL_CATALOG,
    install_local_whisper_model,
    is_local_whisper_installed,
)

VOICE_LANGUAGES = [
    "auto", "pl", "en", "de", "uk", "fr", "es", "it",
    "cs", "sk", "pt", "nl", "sv", "no", "da", "fi",
    "tr", "ja", "ko", "zh",
]


class VoiceLanguageModal(ModalScreen[Optional[str]]):
    """Prompt for entering any ISO language code (or 'auto') for voice dictation."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("enter", "save", "Save"),
    ]

    def __init__(self, current_lang: str = "auto", **kwargs):
        super().__init__(**kwargs)
        self.current_lang = current_lang

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog"):
            with Horizontal(id="modal-header"):
                yield Static("Voice Language Code", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield Static(
                "[dim]Enter 'auto' or any Whisper ISO code (e.g. pl, en, de, uk, fr, es, it, cs, ja, zh):[/dim]\n"
            )
            yield Input(value=self.current_lang, placeholder="auto", id="voice-lang-input")

    def on_mount(self) -> None:
        self.query_one("#voice-lang-input", Input).focus()

    @on(Input.Submitted, "#voice-lang-input")
    def on_submitted(self, event: Input.Submitted) -> None:
        self.action_save()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_save(self) -> None:
        val = self.query_one("#voice-lang-input", Input).value.strip().lower()
        self.dismiss(val or "auto")


class _VoiceTabButton(Static):
    """Clickable tab button in VoiceModelModal header."""

    class Selected(Message):
        def __init__(self, tab_id: str) -> None:
            super().__init__()
            self.tab_id = tab_id

    def __init__(self, tab_id: str, label: str, **kwargs):
        super().__init__(label, classes="voice-tab-btn", **kwargs)
        self.tab_id = tab_id

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.post_message(self.Selected(self.tab_id))


class VoiceModelModal(ModalScreen[Optional[Dict[str, str]]]):
    """Tabbed modal for selecting voice models & voice settings (/voice, /voicemodel)."""

    TABS = [
        ("models", "Models"),
        ("settings", "Settings"),
    ]

    BINDINGS = [
        Binding("escape", "cancel", "Close"),
        Binding("enter", "select_item", "Select"),
        Binding("left", "prev_tab", "Prev Tab", show=False),
        Binding("right", "next_tab", "Next Tab", show=False),
        Binding("ctrl+d", "configure_key", "Set API Key"),
        Binding("ctrl+l", "cycle_language", "Language"),
    ]

    DEFAULT_CSS = """
    VoiceModelModal #voice-tabs {
        width: 100%;
        height: 1;
        margin: 0 0 1 0;
    }
    VoiceModelModal .voice-tab-btn {
        width: 1fr;
        height: 1;
        content-align: center middle;
        padding: 0 1;
        margin-right: 1;
        color: #8b949e;
        background: #161b22;
    }
    VoiceModelModal #voice-tab-settings {
        margin-right: 0;
    }
    VoiceModelModal .voice-tab-btn.active {
        color: #ffffff;
        background: #253449;
        text-style: bold;
    }
    VoiceModelModal #voice-install-status {
        color: #8b949e;
        height: auto;
        margin: 0 0 1 0;
        display: none;
    }
    """

    def __init__(self, initial_tab: str = "models", **kwargs):
        super().__init__(**kwargs)
        self.settings = get_settings()
        self.active_tab: str = initial_tab if initial_tab in ("models", "settings") else "models"
        self._row_entries: List[Dict[str, str]] = []
        self._installing = False

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog"):
            with Horizontal(id="modal-header"):
                yield Static("Voice & Speech-to-Text (/voice)", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")

            with Horizontal(id="voice-tabs"):
                for tid, label in self.TABS:
                    btn = _VoiceTabButton(tid, label, id=f"voice-tab-{tid}")
                    if tid == self.active_tab:
                        btn.add_class("active")
                    yield btn

            yield Static("", id="voice-install-status", markup=True)
            yield OptionList(id="modal-list")

            with Horizontal(id="modal-footer"):
                yield Static("[#8b949e]←/→[/] [#6e7681]Tab[/]   [#8b949e]Ctrl+L[/] [#6e7681]Cycle Lang[/]   [#8b949e]Ctrl+D[/] [#6e7681]API Key[/]")
                yield Static("", id="modal-footer-right")

    @staticmethod
    def _pkg_installed(mod_name: str) -> bool:
        return importlib.util.find_spec(mod_name) is not None

    def _switch_tab(self, tab_id: str) -> None:
        if tab_id not in ("models", "settings") or tab_id == self.active_tab:
            return
        self.active_tab = tab_id
        for tid, _ in self.TABS:
            try:
                btn = self.query_one(f"#voice-tab-{tid}", _VoiceTabButton)
                btn.set_class(tid == self.active_tab, "active")
            except Exception:
                pass
        self.rebuild()

    @on(_VoiceTabButton.Selected)
    def _on_tab_selected(self, msg: _VoiceTabButton.Selected) -> None:
        self._switch_tab(msg.tab_id)

    def action_prev_tab(self) -> None:
        self._switch_tab("models" if self.active_tab == "settings" else "settings")

    def action_next_tab(self) -> None:
        self._switch_tab("settings" if self.active_tab == "models" else "models")

    def on_mount(self) -> None:
        self.rebuild()
        self.query_one("#modal-list", OptionList).focus()

    def _voice_cfg(self) -> Dict[str, str]:
        cfg = self.settings.config.setdefault("voice", {})
        if not isinstance(cfg, dict):
            cfg = {}
            self.settings.config["voice"] = cfg
        return cfg

    def rebuild(self) -> None:
        ol = self.query_one("#modal-list", OptionList)
        prev = ol.highlighted
        ol.clear_options()
        self._row_entries = []

        vcfg = self._voice_cfg()
        cur_prov = str(vcfg.get("provider", "local") or "local").lower()
        cur_mod = str(vcfg.get("model", "small") or "small")
        cur_lang = str(vcfg.get("language", "auto") or "auto")
        cur_mode = str(vcfg.get("mode", "auto-stop") or "auto-stop")

        if self.active_tab == "settings":
            lang_row = Text(no_wrap=True, overflow="ellipsis")
            lang_row.append("  Language:              ", style="dim")
            lang_row.append(cur_lang, style="bold #58a6ff")
            ol.add_option(Option(lang_row, id="voice_set_lang"))
            self._row_entries.append({"kind": "language"})

            mode_row = Text(no_wrap=True, overflow="ellipsis")
            mode_row.append("  Dictation Mode:        ", style="dim")
            mode_row.append(cur_mode, style="bold #e6edf3")
            ol.add_option(Option(mode_row, id="voice_set_mode"))
            self._row_entries.append({"kind": "mode"})

            has_fw = self._pkg_installed("faster_whisper")
            has_sd = self._pkg_installed("sounddevice")
            deps_ok = has_fw and has_sd
            dep_row = Text(no_wrap=True, overflow="ellipsis")
            dep_row.append("  Optional Voice Deps:   ", style="dim")
            if deps_ok:
                dep_row.append("✓ installed (faster-whisper + sounddevice)", style="#3fb950")
            else:
                missing = [n for n, ok in (("faster-whisper", has_fw), ("sounddevice", has_sd)) if not ok]
                dep_row.append(f"↓ install missing ({', '.join(missing)})", style="#d29922")
            ol.add_option(Option(dep_row, id="voice_set_deps"))
            self._row_entries.append({"kind": "install_deps"})

            active_row = Text(no_wrap=True, overflow="ellipsis")
            active_row.append("  Active Model:          ", style="dim")
            active_row.append(f"{cur_prov}:{cur_mod}", style="#8b949e")
            ol.add_option(Option(active_row, id="voice_set_active"))
            self._row_entries.append({"kind": "info"})

            ol.highlighted = min(prev, len(self._row_entries) - 1) if (prev is not None and 0 <= prev < len(self._row_entries)) else 0
            return

        for item in VOICE_MODEL_CATALOG:
            prov = item["provider"]
            mid = item["id"]
            name = item["name"]
            note = item["note"]
            is_active = (prov == cur_prov and mid == cur_mod)
            compact_note = note.split("·")[-1].strip() if "·" in note else note

            row = Text(no_wrap=True, overflow="ellipsis")
            row.append("⌬  " if is_active else "   ", style="bold #58a6ff" if is_active else "")
            row.append(f"{name:<32}", style="bold white" if is_active else "white")
            row.append(f"  {compact_note:<14}", style="dim")

            if prov == "local":
                if is_local_whisper_installed(mid):
                    row.append("  ✓", style="#3fb950")
                else:
                    row.append("  ↓", style="#6e7681")
            else:
                has_key = bool(self.settings.get_api_key(prov))
                if has_key:
                    row.append("  ✓", style="#3fb950")
                else:
                    row.append("  no key", style="#d29922")

            ol.add_option(Option(row, id=f"voice_{prov}_{mid}"))
            self._row_entries.append({"kind": "model", "provider": prov, "model": mid})

        if prev is not None and 0 <= prev < len(self._row_entries):
            ol.highlighted = prev
        else:
            ol.highlighted = 1 if len(self._row_entries) > 1 else 0

    def action_cancel(self) -> None:
        if self._installing:
            self.app.notify("Please wait for the voice model download to finish.", title="Voice", timeout=2.5)
            return
        self.dismiss(None)

    def action_cycle_language(self) -> None:
        if self._installing:
            return
        vcfg = self._voice_cfg()
        cur = str(vcfg.get("language", "auto") or "auto").lower()
        nxt = VOICE_LANGUAGES[(VOICE_LANGUAGES.index(cur) + 1) % len(VOICE_LANGUAGES)] if cur in VOICE_LANGUAGES else "auto"
        vcfg["language"] = nxt
        self.settings.save_config()
        self.rebuild()

    def _edit_language(self) -> None:
        vcfg = self._voice_cfg()
        cur = str(vcfg.get("language", "auto") or "auto").lower()

        def _on_saved(val: Optional[str]) -> None:
            if val:
                vcfg["language"] = val
                self.settings.save_config()
                self.rebuild()

        self.app.push_screen(VoiceLanguageModal(cur), _on_saved)

    def action_configure_key(self) -> None:
        if self._installing:
            return
        ol = self.query_one("#modal-list", OptionList)
        idx = ol.highlighted
        if idx is None or not (0 <= idx < len(self._row_entries)):
            return
        entry = self._row_entries[idx]
        prov = entry.get("provider", "")
        if not prov or prov == "local":
            self.app.notify("Local Whisper does not require an API key.", title="Voice", timeout=2.5)
            return

        from .api_key import ApiKeyModal

        def _on_saved(saved: Optional[bool]) -> None:
            if saved:
                self.rebuild()

        self.app.push_screen(ApiKeyModal(prov), _on_saved)

    def _install_voice_packages(self) -> None:
        if self._installing:
            return
        if self._pkg_installed("faster_whisper") and self._pkg_installed("sounddevice"):
            self.app.notify("Optional voice packages are already installed.", title="Voice", timeout=2.5)
            return
        self._installing = True
        st = self.query_one("#voice-install-status", Static)
        st.styles.display = "block"
        st.update("[b #58a6ff]Installing[/] optional voice packages (faster-whisper, sounddevice)...")

        def _worker() -> None:
            err = ""
            try:
                proc = subprocess.run(
                    [sys.executable, "-m", "pip", "install", "faster-whisper", "sounddevice"],
                    capture_output=True,
                    text=True,
                    timeout=300,
                )
                if proc.returncode != 0:
                    err = (proc.stderr or proc.stdout or f"pip exited with {proc.returncode}").strip().splitlines()[-1]
            except Exception as exc:
                err = str(exc)
            self.app.call_from_thread(self._finish_pkg_install, err)

        threading.Thread(target=_worker, daemon=True).start()

    def _finish_pkg_install(self, err: str) -> None:
        self._installing = False
        st = self.query_one("#voice-install-status", Static)
        if err:
            st.update(f"[#f85149]Package install failed: {err}[/]")
            self.app.notify(err, title="Voice Install Failed", severity="error", timeout=5.0)
            return
        st.update("[b #3fb950]Installed[/] faster-whisper and sounddevice.")
        self.app.notify("Voice packages installed!", title="Voice", timeout=3.0)
        self.rebuild()

    def _install_and_select_local(self, mid: str) -> None:
        self._installing = True
        st = self.query_one("#voice-install-status", Static)
        st.styles.display = "block"
        st.update(
            f"[b #58a6ff]Downloading[/] local Whisper [b white]{mid}[/] into models/whisper/..."
        )

        def _worker() -> None:
            err = ""
            try:
                install_local_whisper_model(mid)
            except Exception as exc:
                err = str(exc)
            self.app.call_from_thread(self._finish_local_install, mid, err)

        threading.Thread(target=_worker, daemon=True).start()

    def _finish_local_install(self, mid: str, err: str) -> None:
        self._installing = False
        if err:
            self.query_one("#voice-install-status", Static).update(f"[#f85149]Install failed: {err}[/]")
            self.app.notify(err, title="Voice Install Failed", severity="error", timeout=5.0)
            return

        vcfg = self._voice_cfg()
        vcfg["provider"] = "local"
        vcfg["model"] = mid
        self.settings.save_config()
        self.rebuild()
        self.query_one("#voice-install-status", Static).update(
            f"[b #3fb950]Installed[/] Whisper [b white]{mid}[/]."
        )
        self.dismiss({"provider": "local", "model": mid, "language": str(vcfg.get("language", "auto"))})

    def action_select_item(self) -> None:
        if self._installing:
            return
        ol = self.query_one("#modal-list", OptionList)
        idx = ol.highlighted
        if idx is None or not (0 <= idx < len(self._row_entries)):
            return
        entry = self._row_entries[idx]
        kind = entry.get("kind")
        if kind == "language":
            self._edit_language()
            return
        if kind == "mode":
            vcfg = self._voice_cfg()
            cur_mode = str(vcfg.get("mode", "auto-stop") or "auto-stop")
            vcfg["mode"] = "push-to-talk" if cur_mode == "auto-stop" else "auto-stop"
            self.settings.save_config()
            self.rebuild()
            return
        if kind == "install_deps":
            self._install_voice_packages()
            return
        if kind == "info":
            self._switch_tab("models")
            return

        prov = entry["provider"]
        mid = entry["model"]
        if prov == "local":
            if not is_local_whisper_installed(mid):
                self._install_and_select_local(mid)
                return
        elif not self.settings.get_api_key(prov):
            self.action_configure_key()
            return

        vcfg = self._voice_cfg()
        vcfg["provider"] = prov
        vcfg["model"] = mid
        self.settings.save_config()
        self.dismiss({"provider": prov, "model": mid, "language": str(vcfg.get("language", "auto"))})

    @on(OptionList.OptionSelected)
    def on_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.action_select_item()
