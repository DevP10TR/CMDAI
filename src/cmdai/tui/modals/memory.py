"""Modal for /memory: view, add, inspect, and delete project memories."""

from __future__ import annotations

import os
from typing import Optional

from rich.markup import escape
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option

from ...core.memory import (
    add_memory_entry,
    clear_memory,
    list_memory_entries,
    remove_memory_entry,
)


class MemoryDetailModal(ModalScreen[Optional[str]]):
    """Stacked modal showing full text of a single memory entry with Delete button."""

    BINDINGS = [
        Binding("escape", "close", "Back", priority=True),
    ]

    DEFAULT_CSS = """
    MemoryDetailModal #modal-dialog {
        width: 72;
        max-width: 92%;
        height: auto;
        max-height: 75%;
    }
    MemoryDetailModal #mem-detail-scroll {
        height: auto;
        max-height: 16;
        margin: 0 0 1 0;
        scrollbar-size-vertical: 1;
        scrollbar-color: #30363d;
    }
    MemoryDetailModal #mem-detail-body {
        color: #e6edf3;
    }
    MemoryDetailModal #mem-delete-btn {
        width: 100%;
        height: 1;
        min-height: 1;
        background: #3a1d20;
        color: #f85149;
        border: none !important;
        text-style: bold;
    }
    MemoryDetailModal #mem-delete-btn:hover,
    MemoryDetailModal #mem-delete-btn:focus {
        background: #4d2529;
        color: #ffffff;
        border: none !important;
    }
    """

    def __init__(self, idx: int, content: str, **kwargs):
        super().__init__(**kwargs)
        self.entry_idx = idx
        self.entry_content = content

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog"):
            with Horizontal(id="modal-header"):
                yield Static(f"Memory #{self.entry_idx}", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            with VerticalScroll(id="mem-detail-scroll"):
                yield Static(self.entry_content, id="mem-detail-body")
            yield Button("Delete memory", id="mem-delete-btn")

    @on(Button.Pressed, "#mem-delete-btn")
    def on_delete_pressed(self) -> None:
        self.dismiss("delete")

    def action_close(self) -> None:
        self.dismiss(None)


class MemoryAddModal(ModalScreen[Optional[str]]):
    """Compact stacked modal for adding a custom project memory note."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", priority=True),
        Binding("enter", "save", "Save", priority=True),
    ]

    DEFAULT_CSS = """
    MemoryAddModal #modal-dialog {
        width: 70;
        max-width: 92%;
        height: auto;
    }
    MemoryAddModal #mem-add-input,
    MemoryAddModal #mem-add-input:focus,
    MemoryAddModal #mem-add-input.-focus {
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
    MemoryAddModal #mem-add-input .input--cursor {
        background: #ffffff;
        color: #0d1117;
    }
    MemoryAddModal #mem-save-btn {
        width: 100%;
        height: 1;
        min-height: 1;
        background: #1b3826;
        color: #7ee787;
        border: none !important;
        text-style: bold;
    }
    MemoryAddModal #mem-save-btn:hover,
    MemoryAddModal #mem-save-btn:focus {
        background: #234730;
        color: #ffffff;
        border: none !important;
    }
    """

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog"):
            with Horizontal(id="modal-header"):
                yield Static("Add Project Memory", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield Input(placeholder="Note to remember for this repository...", id="mem-add-input")
            yield Button("Save", id="mem-save-btn")

    def on_mount(self) -> None:
        self.query_one("#mem-add-input", Input).focus()

    @on(Input.Submitted, "#mem-add-input")
    def on_submitted(self) -> None:
        self.action_save()

    @on(Button.Pressed, "#mem-save-btn")
    def on_save_pressed(self) -> None:
        self.action_save()

    def action_save(self) -> None:
        val = self.query_one("#mem-add-input", Input).value.strip()
        self.dismiss(val or None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class MemoryModal(ModalScreen):
    """Modal displaying memory entries saved by the model or user for this directory."""

    BINDINGS = [
        Binding("escape", "dismiss_modal", "Close"),
        Binding("enter", "inspect_selected", "Open"),
        Binding("ctrl+n", "add_memory", "Add", priority=True),
        Binding("delete", "delete_selected", "Delete"),
        Binding("ctrl+delete", "clear_project", "Clear directory"),
        Binding("up", "cursor_up", "Up", show=False),
        Binding("down", "cursor_down", "Down", show=False),
    ]

    def __init__(self, workdir: str = ".", **kwargs):
        super().__init__(**kwargs)
        self.workdir = workdir
        self._items: list[tuple[str, int, str]] = []

    def compose(self) -> ComposeResult:
        dir_name = os.path.basename(os.path.abspath(self.workdir or ".")) or self.workdir
        with Vertical(id="modal-dialog", classes="sessions-dialog"):
            with Horizontal(id="modal-header"):
                yield Static(f"Memory — {dir_name}", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")

            yield OptionList(id="modal-list")

            with Horizontal(id="modal-footer"):
                yield Static("[#8b949e]Ctrl+N[/] [#6e7681]Add[/]   [#8b949e]Del[/] [#6e7681]Delete[/]   [#8b949e]Ctrl+Del[/] [#6e7681]Clear all[/]")

    def on_mount(self) -> None:
        self._reload_list()
        self.query_one("#modal-list", OptionList).focus()

    def _reload_list(self) -> None:
        data = list_memory_entries(self.workdir)
        ol = self.query_one("#modal-list", OptionList)
        ol.clear_options()
        self._items = []
        dir_name = os.path.basename(os.path.abspath(self.workdir or ".")) or self.workdir
        p_list = data.get("project", [])

        if p_list:
            ol.add_option(Option(Text.from_markup(f"[bold #58a6ff]  ── Directory: {escape(dir_name)} (.cmdaicode/memory.md)[/]"), disabled=True))
            for idx, text in enumerate(p_list, 1):
                oid = f"project:{idx}"
                self._items.append(("project", idx, text))
                t_row = Text.from_markup(f"   [#58a6ff]#{idx}[/]  [white]{escape(text)}[/]")
                t_row.no_wrap = True
                t_row.overflow = "ellipsis"
                ol.add_option(Option(t_row, id=oid))
            ol.highlighted = 1

        if not self._items:
            ol.add_option(
                Option(
                    Text.from_markup(f"  [dim]No memories recorded for '{escape(dir_name)}' yet. Press Ctrl+N to add one.[/]"),
                    disabled=True,
                )
            )

    def action_cursor_up(self) -> None:
        self.query_one("#modal-list", OptionList).action_cursor_up()

    def action_cursor_down(self) -> None:
        self.query_one("#modal-list", OptionList).action_cursor_down()

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)

    def action_add_memory(self) -> None:
        def _on_added(text: Optional[str]) -> None:
            if not text:
                return
            res = add_memory_entry(self.workdir, text)
            if res.get("success"):
                self._reload_list()
            else:
                self.notify(str(res.get("error") or "Failed to save memory."), severity="error")

        self.app.push_screen(MemoryAddModal(), _on_added)

    @on(OptionList.OptionSelected, "#modal-list")
    def on_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.action_inspect_selected()

    def action_inspect_selected(self) -> None:
        ol = self.query_one("#modal-list", OptionList)
        if ol.highlighted is None or not self._items:
            return
        try:
            opt = ol.get_option_at_index(ol.highlighted)
            oid = str(getattr(opt, "id", "") or "")
            if ":" not in oid:
                return
            scope, idx_str = oid.split(":", 1)
            idx_num = int(idx_str)
            match = next((txt for sc, i, txt in self._items if sc == scope and i == idx_num), None)
            if match is None:
                return
        except Exception:
            return

        def _on_detail_done(action: Optional[str]) -> None:
            if action == "delete":
                res = remove_memory_entry(self.workdir, index=idx_num, scope=scope)
                if res.get("success"):
                    self._reload_list()

        self.app.push_screen(MemoryDetailModal(idx_num, match), _on_detail_done)

    def action_delete_selected(self) -> None:
        ol = self.query_one("#modal-list", OptionList)
        if ol.highlighted is None or not self._items:
            return
        try:
            opt = ol.get_option_at_index(ol.highlighted)
            oid = str(getattr(opt, "id", "") or "")
            if ":" not in oid:
                return
            scope, idx_str = oid.split(":", 1)
            res = remove_memory_entry(self.workdir, index=int(idx_str), scope=scope)
            if res.get("success"):
                self._reload_list()
        except Exception:
            pass

    def action_clear_project(self) -> None:
        clear_memory(self.workdir, scope="project")
        self._reload_list()
