"""Agent tools reference: a flat list (like /help) that opens a stacked window.

The list stays free of raw invocations - clicking a tool opens a second
window of the same size with the tool name, its syntax and an example.
"""

from typing import List, Optional, Set

from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from ...core.settings import get_settings
from ...core.tools_catalog import TOOL_DOCS, ToolDoc


class _ToolsSearchInput(Input):
    """Search box that forwards up/down/enter directly to ToolsModal."""

    def on_key(self, event: events.Key) -> None:
        modal = self.screen
        if not isinstance(modal, ToolsModal):
            return
        if event.key == "down":
            event.prevent_default()
            event.stop()
            modal.action_cursor_down()
        elif event.key == "up":
            event.prevent_default()
            event.stop()
            modal.action_cursor_up()
        elif event.key == "enter":
            event.prevent_default()
            event.stop()
            modal.action_open_tool()


class ToolNoteModal(ModalScreen[None]):
    """Tool name plus the way the model calls it."""

    BINDINGS = [
        Binding("escape", "close", "Back", priority=True),
        Binding("enter", "close", "Back", show=False),
    ]

    def __init__(self, doc: ToolDoc, **kwargs):
        super().__init__(**kwargs)
        self.doc = doc

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog", classes="tool-note-dialog"):
            with Horizontal(id="modal-header"):
                yield Static(f"[bold #58a6ff]{self.doc.name}[/]", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield Static(f"[dim]{self.doc.summary}[/]", id="releases-hint")
            with VerticalScroll(id="releases-preview"):
                t = Text()
                t.append("Syntax\n", style="bold #8b949e")
                t.append(f"  {self.doc.syntax}\n\n", style="#7ee787")
                t.append("Example\n", style="bold #8b949e")
                t.append(f"  {self.doc.example}\n", style="#c9d1d9")
                yield Static(t, id="releases-body")

    def action_close(self) -> None:
        self.dismiss(None)


class ToolsModal(ModalScreen[None]):
    """Searchable agent tools list with per-tool enable/disable toggle."""

    BINDINGS = [
        Binding("escape", "close", "Close"),
        Binding("enter", "open_tool", "Open"),
        Binding("space", "toggle_tool", "Enable / Disable"),
        Binding("up", "cursor_up", "Up", show=False),
        Binding("down", "cursor_down", "Down", show=False),
    ]

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.settings = get_settings()
        self.disabled_tools: Set[str] = {
            str(t).strip().lower()
            for t in (self.settings.config.get("disabled_tools") or [])
            if str(t).strip()
        }
        self._filtered_docs: List[ToolDoc] = list(TOOL_DOCS)

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog", classes="tools-dialog"):
            with Horizontal(id="modal-header"):
                yield Static("Agent Tools", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield _ToolsSearchInput(placeholder="Search tools...", id="modal-search")
            yield OptionList(id="tools-list")
            with Horizontal(id="modal-footer"):
                yield Static("[#8b949e]Space[/] [#6e7681]Enable / Disable[/]", id="modal-footer-left")
                yield Static("", id="modal-footer-right")

    def on_mount(self) -> None:
        self._refresh_options()
        self.query_one("#tools-list", OptionList).focus()

    def _refresh_options(self, query: str = "", preserve_idx: Optional[int] = None) -> None:
        ol = self.query_one("#tools-list", OptionList)
        q = query.strip().lower()
        self._filtered_docs = [
            doc for doc in TOOL_DOCS
            if not q or q in doc.name.lower() or q in doc.summary.lower()
        ]
        ol.clear_options()
        if not self._filtered_docs:
            ol.add_option(Option(Text("  No matching tools found.", style="dim"), id="__NONE__", disabled=True))
            return
        for doc in self._filtered_docs:
            is_off = doc.name.lower() in self.disabled_tools
            summary = doc.summary if len(doc.summary) <= 44 else doc.summary[:41].rstrip() + "..."
            row = Text(no_wrap=True, overflow="ellipsis")
            if is_off:
                row.append("  ○ ", style="#6e7681")
                row.append(f"{doc.name:<12}", style="#6e7681")
                row.append(summary, style="#6e7681")
            else:
                row.append("  ● ", style="#58a6ff")
                row.append(f"{doc.name:<12}", style="bold #58a6ff")
                row.append(summary, style="#8b949e")
            ol.add_option(Option(row, id=doc.name))
        if preserve_idx is not None and 0 <= preserve_idx < len(self._filtered_docs):
            ol.highlighted = preserve_idx
        else:
            ol.highlighted = 0

    @on(Input.Changed, "#modal-search")
    def on_search_changed(self, event: Input.Changed) -> None:
        self._refresh_options(event.value)

    @on(Input.Submitted, "#modal-search")
    def on_search_submitted(self, event: Input.Submitted) -> None:
        self.query_one("#tools-list", OptionList).focus()

    def _index(self) -> Optional[int]:
        return self.query_one("#tools-list", OptionList).highlighted

    def action_cursor_up(self) -> None:
        self.query_one("#tools-list", OptionList).action_cursor_up()

    def action_cursor_down(self) -> None:
        self.query_one("#tools-list", OptionList).action_cursor_down()

    def action_toggle_tool(self) -> None:
        idx = self._index()
        if idx is None or not (0 <= idx < len(self._filtered_docs)):
            return
        doc = self._filtered_docs[idx]
        key = doc.name.lower()
        if key in self.disabled_tools:
            self.disabled_tools.remove(key)
        else:
            self.disabled_tools.add(key)
        self.settings.config["disabled_tools"] = sorted(self.disabled_tools)
        self.settings.save_config()
        q = self.query_one("#modal-search", Input).value
        self._refresh_options(q, preserve_idx=idx)

    def action_open_tool(self) -> None:
        idx = self._index()
        if idx is not None and 0 <= idx < len(self._filtered_docs):
            self.app.push_screen(ToolNoteModal(self._filtered_docs[idx]))

    def action_close(self) -> None:
        self.dismiss(None)

    @on(OptionList.OptionSelected, "#tools-list")
    def on_selected(self, event: OptionList.OptionSelected) -> None:
        self.action_open_tool()
