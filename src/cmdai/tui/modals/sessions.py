import time
from datetime import datetime, date
from typing import Any, Dict, List, Optional
from rich.markup import escape
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option

from ...core.capabilities import clean_model_name
from ...core.sessions import SessionManager


def format_day_header(dt_str: str) -> str:
    """Format date string YYYY-MM-DD into 'Friday, 11.11.2026'."""
    try:
        d = datetime.strptime(dt_str[:10], "%Y-%m-%d").date()
        today = date.today()
        day_name = d.strftime("%A")
        formatted_date = d.strftime("%d.%m.%Y")
        if d == today:
            return f"{day_name}, {formatted_date} (Today)"
        elif (today - d).days == 1:
            return f"{day_name}, {formatted_date} (Yesterday)"
        else:
            return f"{day_name}, {formatted_date}"
    except Exception:
        return dt_str[:10] if dt_str else "Saved Sessions"


class RenameSessionModal(ModalScreen[Optional[str]]):
    """Compact stacked modal to rename a saved session."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", priority=True),
        Binding("enter", "save", "Save", priority=True),
    ]

    DEFAULT_CSS = """
    RenameSessionModal #modal-dialog {
        width: 64;
        max-width: 90%;
        height: auto;
    }
    RenameSessionModal #rename-input,
    RenameSessionModal #rename-input:focus,
    RenameSessionModal #rename-input.-focus {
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
    RenameSessionModal #rename-input .input--cursor {
        background: #ffffff;
        color: #0d1117;
    }
    RenameSessionModal #rename-save-btn {
        width: 100%;
        height: 1;
        min-height: 1;
        background: #1b3826;
        color: #7ee787;
        border: none !important;
        text-style: bold;
    }
    RenameSessionModal #rename-save-btn:hover,
    RenameSessionModal #rename-save-btn:focus {
        background: #234730;
        color: #ffffff;
        border: none !important;
    }
    """

    def __init__(self, current_title: str = "", **kwargs):
        super().__init__(**kwargs)
        self.current_title = current_title

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog"):
            with Horizontal(id="modal-header"):
                yield Static("Rename Conversation", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield Input(value=self.current_title, placeholder="Conversation title...", id="rename-input")
            yield Button("Save", id="rename-save-btn")

    def on_mount(self) -> None:
        inp = self.query_one("#rename-input", Input)
        inp.focus()
        try:
            inp.cursor_position = len(inp.value)
        except Exception:
            pass

    @on(Input.Submitted, "#rename-input")
    def on_submitted(self) -> None:
        self.action_save()

    @on(Button.Pressed, "#rename-save-btn")
    def on_save_pressed(self) -> None:
        self.action_save()

    def action_save(self) -> None:
        val = self.query_one("#rename-input", Input).value.strip()
        self.dismiss(val or None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class SessionSearchInput(Input):
    """Search input that owns arrow-key navigation for the session list.

    Up/Down are deliberately *not* bound on the screen: a key can only travel
    down one path (binding or widget handler), so there is no way for a single
    press to advance the list twice.
    """

    def on_key(self, event: events.Key) -> None:
        modal = self.screen
        if not isinstance(modal, SessionsModal):
            return
        if event.key == "down":
            event.prevent_default()
            event.stop()
            modal.action_cursor_down()
        elif event.key == "up":
            event.prevent_default()
            event.stop()
            modal.action_cursor_up()


class SessionsModal(ModalScreen[str]):
    """Modal for browsing, reopening, renaming, and deleting saved sessions with live search."""

    SPINNER_FRAMES = ["⌬", "✻"]

    BINDINGS = [
        Binding("escape", "cancel", "Close"),
        Binding("enter", "load_session", "Open"),
        Binding("ctrl+r", "rename_session", "Rename", priority=True),
        Binding("delete", "delete_session", "Delete"),
        Binding("ctrl+delete", "clear_all", "Clear all"),
    ]

    def __init__(self, workdir: Optional[str] = None, **kwargs):
        super().__init__(**kwargs)
        self.workdir = workdir
        self.session_manager = SessionManager(project_dir=workdir)
        self.all_sessions: List[Dict[str, Any]] = []
        self.filtered_sessions: List[Dict[str, Any]] = []
        self._sessions_by_id: Dict[str, Dict[str, Any]] = {}
        self._last_nav_ts: float = 0.0
        self._spin_idx = 0

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog", classes="sessions-dialog sessions-nav"):
            with Horizontal(id="modal-header"):
                yield Static("Saved Conversations", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")

            yield SessionSearchInput(placeholder="Type to filter conversations...", id="modal-search")

            yield OptionList(id="modal-list")

            with Horizontal(id="modal-footer"):
                yield Static("[#8b949e]Ctrl+R[/] [#6e7681]Rename[/]   [#8b949e]Del[/] [#6e7681]Delete[/]   [#8b949e]Ctrl+Del[/] [#6e7681]Clear all[/]")

    def on_mount(self) -> None:
        self.all_sessions = self.session_manager.list_sessions(current_dir=self.workdir)
        self.filtered_sessions = list(self.all_sessions)
        self._sessions_by_id: Dict[str, Dict[str, Any]] = {}
        self._last_nav_ts = 0.0
        self.refresh_list()
        inp = self.query_one("#modal-search", SessionSearchInput)
        inp.focus()
        # Repaint only the rows whose badge is spinning. The option list itself
        # is never cleared/rebuilt here, so highlight and scroll cannot jump.
        self.set_interval(0.35, self._tick_spinner)

    def _animated_sessions(self) -> tuple:
        """Session ids with a live badge: (generating, background-running)."""
        app = getattr(self, "app", None)
        active = {str(x) for x in (getattr(app, "_active_generation_sessions", set()) or set())}
        from ...agent.tasks import BackgroundTaskManager
        bg_mgr = BackgroundTaskManager.get_instance()
        running = {
            str(x.get("session_id") or "")
            for x in bg_mgr.list_subagents()
            if x.get("background") and x.get("status") == "running"
        }
        running |= {
            str(t.get("session_id") or "")
            for t in bg_mgr.list_tasks()
            if t.get("running")
        }
        running.discard("")
        return active, running

    def _tick_spinner(self) -> None:
        if not self.is_mounted:
            return
        active, running = self._animated_sessions()
        animated = active | running
        if not animated:
            return
        self._spin_idx = (self._spin_idx + 1) % len(self.SPINNER_FRAMES)
        try:
            ol = self.query_one("#modal-list", OptionList)
        except Exception:
            return
        for sid in animated:
            session = self._sessions_by_id.get(sid)
            if session is None:
                continue
            try:
                ol.replace_option_prompt(sid, self._render_session_row(session, sid, active, running))
            except Exception:
                pass

    @on(Input.Submitted, "#modal-search")
    def on_search_submitted(self) -> None:
        """Enter in the filter opens the highlighted session.

        The search Input owns the `enter` key (Textual posts Input.Submitted),
        so the screen's `Binding("enter", "load_session")` never runs while the
        filter has focus.  This is the same pattern the rename dialog uses.
        """
        self.action_load_session()

    @on(Input.Changed, "#modal-search")
    def on_search_changed(self, event: Input.Changed) -> None:
        query = event.value.strip().lower()
        if not query:
            self.filtered_sessions = list(self.all_sessions)
        else:
            self.filtered_sessions = [
                s for s in self.all_sessions
                if query in str(s.get("title", "")).lower()
                or query in str(s.get("id", "")).lower()
                or query in str(s.get("created_at", "")).lower()
                or query in str(s.get("display_date", "")).lower()
                or query in str(s.get("last_written_at", "")).lower()
                or query in str(s.get("relative_time", "")).lower()
                or query in str(s.get("model_id", "")).lower()
                or query in str(s.get("directory", "")).lower()
                or query in str(s.get("dir_name", "")).lower()
            ]
        self.refresh_list()

    def refresh_list(self, preserve_highlight: bool = False) -> None:
        ol = self.query_one("#modal-list", OptionList)
        curr_sid = None
        saved_scroll_y = getattr(ol, "scroll_y", 0) if preserve_highlight else 0
        if preserve_highlight and ol.highlighted is not None:
            try:
                opt = ol.get_option_at_index(ol.highlighted)
                curr_sid = getattr(opt, "id", None)
            except Exception:
                curr_sid = None

        ol.clear_options()
        self._sessions_by_id = {}

        if not self.filtered_sessions:
            ol.highlighted = None
            ol.add_option(Option(Text("  No matching sessions found", style="dim"), disabled=True))
            return

        active, running = self._animated_sessions()
        last_day_key = None

        for s in self.filtered_sessions:
            try:
                sid = str(s.get("id") or "")
                if sid:
                    self._sessions_by_id[sid] = s

                disp_date = str(s.get("display_date") or s.get("last_written_at") or s.get("created_at") or "").strip()
                day_key = disp_date[:10] if len(disp_date) >= 10 else ""

                # Insert subtle day header separator when day changes
                if day_key and day_key != last_day_key:
                    if last_day_key is not None:
                        ol.add_option(Option(Text(""), disabled=True))
                    header_title = format_day_header(day_key)
                    t_sep = Text.from_markup(f"[bold #58a6ff]  {header_title}[/]")
                    t_sep.no_wrap = True
                    t_sep.overflow = "ellipsis"
                    ol.add_option(Option(t_sep, disabled=True))
                    last_day_key = day_key
                elif not day_key and last_day_key is not None and last_day_key != "other":
                    ol.add_option(Option(Text(""), disabled=True))
                    t_sep = Text.from_markup("[bold #8b949e]  Other[/]")
                    t_sep.no_wrap = True
                    t_sep.overflow = "ellipsis"
                    ol.add_option(Option(t_sep, disabled=True))
                    last_day_key = "other"

                ol.add_option(Option(self._render_session_row(s, sid, active, running), id=sid))
            except Exception:
                pass

        if curr_sid:
            try:
                ol.highlighted = ol.get_option_index(curr_sid)
            except Exception:
                pass

        if ol.highlighted is None and ol.option_count > 0:
            for i in range(ol.option_count):
                opt = ol.get_option_at_index(i)
                if not getattr(opt, "disabled", False):
                    ol.highlighted = i
                    break

        if preserve_highlight and saved_scroll_y > 0:
            try:
                ol.scroll_to(y=saved_scroll_y, animate=False, immediate=True)
            except Exception:
                pass

    def _render_session_row(self, s: Dict[str, Any], sid: str, active: set, running: set) -> Text:
        """Build one session row; also used to repaint spinning badges in place."""
        app = getattr(self, "app", None)
        curr_id = str(getattr(app, "current_session_id", "") or "")
        is_active = bool(sid and sid == curr_id)

        icon = self.SPINNER_FRAMES[self._spin_idx % len(self.SPINNER_FRAMES)]
        if sid in running:
            badge = f"[b #f0883e]{icon}  [/]"
        elif sid in active:
            badge = f"[b #58a6ff]{icon}  [/]"
        elif is_active:
            badge = "[b #58a6ff]●  [/]"
        else:
            badge = "   "

        disp_date = str(s.get("display_date") or s.get("last_written_at") or s.get("created_at") or "").strip()
        time_str = disp_date[11:16] if len(disp_date) >= 16 else (disp_date[-5:] if len(disp_date) >= 5 else "")
        tok_str = str(s.get("tokens_str") or "").strip()

        # Fixed-width aligned right columns so times line up vertically
        time_col = f"{time_str:>5}" if time_str else "     "
        tok_col = f"{tok_str:>10}" if tok_str else " " * 10
        right_plain = f"{time_col}  {tok_col}"
        right_markup = (
            (f"[#6e7681]{time_col}[/]" if time_str else time_col)
            + "  "
            + (f"[#7ee787]{tok_col}[/]" if tok_str else tok_col)
        )

        target_w = 88
        badge_plain_len = 3
        max_title_len = max(24, target_w - badge_plain_len - len(right_plain) - 2)
        raw_title = str(s.get("title") or "Untitled").strip().replace("\n", " ")
        if len(raw_title) > max_title_len:
            title_str = raw_title[:max_title_len - 1] + "…"
        else:
            title_str = raw_title

        pad_len = max(2, target_w - badge_plain_len - len(title_str) - len(right_plain))
        spaces = " " * pad_len
        title_style = "bold #e6edf3" if is_active else "#c9d1d9"
        row = f"{badge}[{title_style}]{escape(title_str)}[/]{spaces}{right_markup}"
        t_row = Text.from_markup(row)
        t_row.no_wrap = True
        t_row.overflow = "ellipsis"
        return t_row

    def _nearest_enabled(self, start: int, delta: int) -> Optional[int]:
        """First enabled option at or after `start` walking in `delta` direction."""
        try:
            ol = self.query_one("#modal-list", OptionList)
            idx = start
            for _ in range(ol.option_count + 1):
                if not (0 <= idx < ol.option_count):
                    return None
                if not getattr(ol.get_option_at_index(idx), "disabled", False):
                    return idx
                idx += delta
        except Exception:
            return None
        return None

    def _move_selection(self, delta: int) -> None:
        """Advance the highlight by exactly one session row (no wrap, no focus tricks)."""
        now = time.monotonic()
        # One physical key press must never move the list twice, regardless of
        # how many handlers the runtime happens to invoke for that press.
        if now - getattr(self, "_last_nav_ts", 0.0) < 0.02:
            return
        self._last_nav_ts = now
        try:
            ol = self.query_one("#modal-list", OptionList)
            if ol.option_count <= 0:
                return
            current = ol.highlighted
            in_range = current is not None and 0 <= current < ol.option_count
            start = (current + delta) if in_range else 0
            target = self._nearest_enabled(start, delta)
            if target is None or target == current:
                return
            ol.highlighted = target
            ol.scroll_to_highlight()
        except Exception:
            pass

    def action_focus_list(self) -> None:
        ol = self.query_one("#modal-list", OptionList)
        ol.focus()
        if ol.option_count > 0 and ol.highlighted is None:
            for i in range(ol.option_count):
                opt = ol.get_option_at_index(i)
                if not getattr(opt, "disabled", False):
                    ol.highlighted = i
                    break

    def action_cancel(self) -> None:
        self.dismiss("")

    def action_load_session(self) -> None:
        ol = self.query_one("#modal-list", OptionList)
        idx = ol.highlighted
        if idx is not None and 0 <= idx < ol.option_count:
            try:
                opt = ol.get_option_at_index(idx)
                if opt and opt.id and not getattr(opt, "disabled", False):
                    self.dismiss(str(opt.id))
                    return
            except Exception:
                pass
        # Fallback to first non-disabled session
        if self.filtered_sessions:
            self.dismiss(str(self.filtered_sessions[0]["id"]))

    def action_cursor_up(self) -> None:
        self._move_selection(-1)

    def action_cursor_down(self) -> None:
        self._move_selection(1)

    def action_rename_session(self) -> None:
        ol = self.query_one("#modal-list", OptionList)
        idx = ol.highlighted
        if idx is None or not (0 <= idx < ol.option_count):
            return
        try:
            opt = ol.get_option_at_index(idx)
            if not opt or not opt.id or getattr(opt, "disabled", False):
                return
            sid = str(opt.id)
        except Exception:
            return
        current_item = next((s for s in self.all_sessions if str(s.get("id") or "") == sid), None)
        current_title = str(current_item.get("title") or "") if current_item else ""

        def _on_renamed(new_title: Optional[str]) -> None:
            if not new_title or new_title == current_title:
                return
            if self.session_manager.rename_session(sid, new_title):
                app = getattr(self, "app", None)
                if app is not None:
                    if str(getattr(app, "current_session_id", "") or "") == sid:
                        app.session_title = new_title
                        try:
                            app._update_terminal_title()
                        except Exception:
                            pass
                    try:
                        app._refresh_session_tabs()
                    except Exception:
                        pass
                self.all_sessions = self.session_manager.list_sessions(current_dir=self.workdir)
                inp = self.query_one("#modal-search", SessionSearchInput)
                self.on_search_changed(Input.Changed(inp, inp.value))
                try:
                    ol2 = self.query_one("#modal-list", OptionList)
                    ol2.highlighted = ol2.get_option_index(sid)
                except Exception:
                    pass

        self.app.push_screen(RenameSessionModal(current_title=current_title), _on_renamed)

    def action_delete_session(self) -> None:
        ol = self.query_one("#modal-list", OptionList)
        idx = ol.highlighted
        if idx is not None and 0 <= idx < ol.option_count:
            try:
                opt = ol.get_option_at_index(idx)
                if opt and opt.id and not getattr(opt, "disabled", False):
                    s_id = str(opt.id)
                    self.session_manager.delete_session(s_id)
                    self.all_sessions = self.session_manager.list_sessions(current_dir=self.workdir)
                    inp = self.query_one("#modal-search", SessionSearchInput)
                    self.on_search_changed(Input.Changed(inp, inp.value))
            except Exception:
                pass

    def action_clear_all(self) -> None:
        self.session_manager.clear_all_sessions()
        self.all_sessions = []
        self.filtered_sessions = []
        self.refresh_list()

    @on(OptionList.OptionSelected)
    def on_option_selected(self, event: OptionList.OptionSelected) -> None:
        opt = getattr(event, "option", None)
        opt_id = getattr(opt, "id", None) or getattr(event, "option_id", None)
        if opt_id and not getattr(opt, "disabled", False):
            self.dismiss(str(opt_id))
        else:
            self.action_load_session()
