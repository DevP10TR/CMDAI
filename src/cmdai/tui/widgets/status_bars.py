from __future__ import annotations

import difflib
import json
import os
import re
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from rich.markdown import Markdown
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Button, Static, TextArea

from ...agent.render import (
    render_command_output,
    render_edit_diff_opencode,
    render_edit_diff_side_by_side,
    render_tool_header,
)
from ...core.capabilities import clean_model_name


class SessionTabCloseBtn(Static):
    class Clicked(Message):
        def __init__(self, session_id: str):
            super().__init__()
            self.session_id = session_id

    def __init__(self, session_id: str, **kwargs):
        super().__init__("×", classes="tab-close", **kwargs)
        self.session_id = session_id

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.post_message(self.Clicked(self.session_id))


class SessionTabItem(Horizontal):
    class Selected(Message):
        def __init__(self, session_id: str):
            super().__init__()
            self.session_id = session_id

    class Closed(Message):
        def __init__(self, session_id: str):
            super().__init__()
            self.session_id = session_id

    def __init__(self, session_id: str, title: str, is_active: bool = False, is_running: bool = False, spinner_frame: str = "⌬", **kwargs):
        active_cls = "active" if is_active else "inactive"
        super().__init__(classes=f"session-tab-item {active_cls}", **kwargs)
        self.session_id = session_id
        self.title_text = title or "New session"
        self.is_active = is_active
        self.tab_running = bool(is_running)
        self.spinner_frame = spinner_frame or "⌬"
        self.is_hovered = False
        self._scroll_offset = 0
        self._pause_ticks = 0
        self._scroll_timer = None

    @property
    def visible_width(self) -> int:
        reserve = 6 if self.tab_running else 4
        if self.size.width > reserve:
            return max(6, self.size.width - reserve)
        return 16 if self.tab_running else 18

    def compose(self) -> ComposeResult:
        from rich.text import Text
        spin_cls = "tab-spinner" if self.tab_running else "tab-spinner hidden"
        spin_txt = Text(f"{self.spinner_frame} ", style="bold #58a6ff") if self.tab_running else Text("")
        yield Static(spin_txt, classes=spin_cls)
        w = self.visible_width
        display_title = self.title_text
        if len(display_title) > w:
            display_title = display_title[: max(4, w - 1)] + "…"
        yield Static(display_title, classes="tab-title")
        yield SessionTabCloseBtn(self.session_id)

    def set_running(self, is_running: bool, frame: str = "⌬") -> None:
        from rich.text import Text
        changed = (self.tab_running != bool(is_running))
        self.tab_running = bool(is_running)
        self.spinner_frame = frame or "⌬"
        try:
            sp = self.query_one(".tab-spinner", Static)
            if self.tab_running:
                sp.remove_class("hidden")
                sp.display = True
                sp.update(Text(f"{self.spinner_frame} ", style="bold #58a6ff"))
            else:
                sp.add_class("hidden")
                sp.display = False
                sp.update("")
        except Exception:
            pass
        if changed and not self.is_hovered:
            self._update_static_title()

    def on_mount(self) -> None:
        self._update_static_title()

    def on_resize(self, event: events.Resize) -> None:
        if not self.is_hovered:
            self._update_static_title()

    def on_enter(self, event: events.Enter) -> None:
        self.is_hovered = True
        self.add_class("hovered")
        w = self.visible_width
        if len(self.title_text) > w:
            self._scroll_offset = 0
            self._pause_ticks = 2
            if self._scroll_timer is not None:
                self._scroll_timer.stop()
            self._scroll_timer = self.set_interval(0.12, self._tick_marquee)

    def on_leave(self, event: events.Leave) -> None:
        self.is_hovered = False
        self.remove_class("hovered")
        if self._scroll_timer is not None:
            self._scroll_timer.stop()
            self._scroll_timer = None
        self._scroll_offset = 0
        self._update_static_title()

    def _tick_marquee(self) -> None:
        if not self.is_hovered:
            return
        w = self.visible_width
        max_offset = len(self.title_text) - w
        if max_offset <= 0:
            return
        if self._pause_ticks > 0:
            self._pause_ticks -= 1
            return
        self._scroll_offset += 1
        if self._scroll_offset > max_offset + 3:
            self._scroll_offset = 0
            self._pause_ticks = 3
        offset = min(self._scroll_offset, max_offset)
        slice_text = self.title_text[offset : offset + w]
        try:
            self.query_one(".tab-title", Static).update(slice_text)
        except Exception:
            pass

    def _update_static_title(self) -> None:
        w = self.visible_width
        t = self.title_text or "New session"
        if len(t) > w:
            display = t[: max(4, w - 1)] + "…"
        else:
            display = t
        try:
            self.query_one(".tab-title", Static).update(display)
        except Exception:
            pass

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.post_message(self.Selected(self.session_id))

    @on(SessionTabCloseBtn.Clicked)
    def on_close_clicked(self, msg: SessionTabCloseBtn.Clicked) -> None:
        msg.stop()
        self.post_message(self.Closed(self.session_id))


class SessionNewTabBtn(Static):
    class Requested(Message):
        pass

    def __init__(self, **kwargs):
        super().__init__("+", classes="session-new-tab-btn", **kwargs)

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.post_message(self.Requested())


class SessionTabsBar(Horizontal):
    DEFAULT_CSS = """
    SessionTabsBar {
        dock: top;
        height: 1;
        width: 100%;
        background: #000000;
        padding: 0;
        margin: 0;
        overflow-x: auto;
        scrollbar-size-horizontal: 0;
    }
    SessionTabsBar.hidden {
        display: none !important;
    }
    .session-tab-item {
        width: 1fr;
        max-width: 32;
        min-width: 10;
        height: 1;
        background: #000000;
        color: #8b949e;
        margin: 0;
        padding: 0 1;
        border: none;
    }
    .session-tab-item.active {
        background: #161b22;
        color: #ffffff;
        text-style: bold;
        border: none;
    }
    .session-tab-item:hover,
    .session-tab-item.hovered {
        color: #c9d1d9;
    }
    .session-tab-item.active:hover,
    .session-tab-item.active.hovered {
        background: #161b22;
        color: #ffffff;
    }
    .session-tab-item .tab-spinner {
        width: 2;
        height: 1;
        padding: 0;
        color: #58a6ff;
        text-style: bold;
    }
    .session-tab-item .tab-spinner.hidden {
        display: none;
    }
    .session-tab-item .tab-title {
        width: 1fr;
        height: 1;
        padding: 0;
    }
    .session-tab-item .tab-close {
        width: 1;
        height: 1;
        margin: 0 0 0 1;
        color: #6e7681;
        display: none;
    }
    .session-tab-item.active .tab-close,
    .session-tab-item:hover .tab-close,
    .session-tab-item.hovered .tab-close {
        display: block;
    }
    .session-tab-item .tab-close:hover {
        color: #f0f6fc;
        text-style: bold;
    }
    .session-new-tab-btn {
        width: 3;
        height: 1;
        background: #000000;
        color: #8b949e;
        padding: 0;
        margin: 0;
        text-align: center;
        content-align: center middle;
    }
    .session-new-tab-btn:hover {
        background: #161b22;
        color: #f0f6fc;
    }
    """

    class TabSelected(Message):
        def __init__(self, session_id: str):
            super().__init__()
            self.session_id = session_id

    class TabClosed(Message):
        def __init__(self, session_id: str):
            super().__init__()
            self.session_id = session_id

    class NewTabRequested(Message):
        pass

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._sessions: List[Dict[str, Any]] = []
        self._active_id: str = ""

    def on_mount(self) -> None:
        self.rebuild_tabs()

    def update_tabs(self, sessions: List[Dict[str, Any]], active_id: str) -> None:
        self._sessions = list(sessions)
        self._active_id = str(active_id)
        if len(self._sessions) <= 1:
            self.add_class("hidden")
            self.display = False
        else:
            self.remove_class("hidden")
            self.display = True
            if self.is_mounted:
                self.rebuild_tabs()

    def rebuild_tabs(self) -> None:
        self.remove_children()
        if len(self._sessions) <= 1:
            self.add_class("hidden")
            self.display = False
            return
        self.remove_class("hidden")
        self.display = True
        for s in self._sessions:
            sid = str(s.get("session_id", ""))
            title = str(s.get("title", "") or "New session")
            is_active = (sid == self._active_id)
            is_running = bool(s.get("is_running", False))
            self.mount(SessionTabItem(session_id=sid, title=title, is_active=is_active, is_running=is_running))
        self.mount(SessionNewTabBtn())

    def update_running_states(self, running_ids: set, frame: str = "⌬") -> None:
        try:
            for child in self.children:
                if isinstance(child, SessionTabItem):
                    child.set_running(child.session_id in running_ids, frame=frame)
        except Exception:
            pass

    @on(SessionTabItem.Selected)
    def _on_tab_selected(self, msg: SessionTabItem.Selected) -> None:
        msg.stop()
        self.post_message(self.TabSelected(msg.session_id))

    @on(SessionTabItem.Closed)
    def _on_tab_closed(self, msg: SessionTabItem.Closed) -> None:
        msg.stop()
        self.post_message(self.TabClosed(msg.session_id))

    @on(SessionNewTabBtn.Requested)
    def _on_new_requested(self, msg: SessionNewTabBtn.Requested) -> None:
        msg.stop()
        self.post_message(self.NewTabRequested())



class TimelineArrow(Static):
    class Clicked(Message):
        def __init__(self, direction: str):
            super().__init__()
            self.direction = direction

    def __init__(self, symbol: str, direction: str, **kwargs):
        super().__init__(symbol, classes=f"timeline-arrow timeline-arrow-{direction}", **kwargs)
        self.direction = direction

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.post_message(self.Clicked(self.direction))


class TimelineDot(Static):
    class Selected(Message):
        def __init__(self, turn_idx: int, turn_id: int):
            super().__init__()
            self.turn_idx = turn_idx
            self.turn_id = turn_id

    def __init__(
        self,
        turn_idx: int,
        turn_id: int,
        prompt_text: str,
        index: int,
        total: int,
        time_str: str = "",
        is_active: bool = False,
        **kwargs
    ):
        active_cls = "active" if is_active else "inactive"
        super().__init__("●", classes=f"timeline-dot {active_cls}", **kwargs)
        self.turn_idx = turn_idx
        self.turn_id = turn_id
        self.prompt_text = prompt_text
        self.index = index
        self.total = total
        self.time_str = time_str
        self.is_active = is_active
        self._build_tooltip()

    def _build_tooltip(self) -> None:
        from rich.text import Text
        from rich.markup import escape
        
        clean_prompt = (self.prompt_text or "").strip().replace("\r", "")
        lines = [l for l in clean_prompt.split("\n") if l.strip()]
        if lines:
            first_line = lines[0][:40] + ("…" if len(lines[0]) > 40 or len(lines) > 1 else "")
        else:
            first_line = "User prompt"
            
        safe_prompt = escape(first_line)
        counter_text = f"{self.index} of {self.total}"
        if self.time_str:
            target_width = max(len(first_line), len(counter_text) + 2 + len(self.time_str))
            pad = " " * max(2, target_width - len(counter_text) - len(self.time_str))
            content = f"[bold #e6edf3]{safe_prompt}[/]\n\n[dim #8b949e]{counter_text}[/]{pad}[dim #8b949e]{self.time_str}[/]"
        else:
            content = f"[bold #e6edf3]{safe_prompt}[/]\n\n[dim #8b949e]{counter_text}[/]"
        self.tooltip = Text.from_markup(content)

    def set_active(self, is_active: bool) -> None:
        self.is_active = is_active
        if is_active:
            self.add_class("active")
            self.remove_class("inactive")
        else:
            self.remove_class("active")
            self.add_class("inactive")

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.post_message(self.Selected(self.turn_idx, self.turn_id))


class TimelineRail(Vertical):
    class TurnSelected(Message):
        def __init__(self, turn_idx: int, turn_id: int):
            super().__init__()
            self.turn_idx = turn_idx
            self.turn_id = turn_id

    class ScrollRequested(Message):
        def __init__(self, direction: str):
            super().__init__()
            self.direction = direction

    def __init__(self, **kwargs):
        super().__init__(classes="hidden", **kwargs)
        self._turns: List[Dict[str, Any]] = []
        self._active_turn_idx: Optional[int] = None

    def compose(self) -> ComposeResult:
        yield TimelineArrow("▲", direction="up", id="timeline-arrow-up")
        yield VerticalScroll(id="timeline-dots-container", classes="timeline-dots-scroll")
        yield TimelineArrow("▼", direction="down", id="timeline-arrow-down")

    def update_turns(self, turns: List[Dict[str, Any]], active_turn_idx: Optional[int] = None) -> None:
        self._turns = list(turns)
        total = len(self._turns)
        if active_turn_idx is not None and 0 <= active_turn_idx < total:
            self._active_turn_idx = active_turn_idx
        elif total > 0:
            self._active_turn_idx = total - 1
        else:
            self._active_turn_idx = None

        if total <= 1:
            self.add_class("hidden")
            self.display = False
        else:
            self.remove_class("hidden")
            self.display = True
            if self.is_mounted:
                self.rebuild_dots()

    def set_active_turn_idx(self, turn_idx: int) -> None:
        self._active_turn_idx = turn_idx
        try:
            container = self.query_one("#timeline-dots-container", VerticalScroll)
            for dot in container.children:
                if isinstance(dot, TimelineDot) and not getattr(dot, "_pruning", False):
                    dot.set_active(dot.turn_idx == turn_idx)
        except Exception:
            pass

    def rebuild_dots(self) -> None:
        try:
            container = self.query_one("#timeline-dots-container", VerticalScroll)
        except Exception:
            return

        total = len(self._turns)
        active_idx = self._active_turn_idx if self._active_turn_idx is not None else (total - 1 if total > 0 else None)

        dots = [d for d in container.children if isinstance(d, TimelineDot) and not getattr(d, "_pruning", False)]

        while len(dots) > total:
            excess = dots.pop()
            excess.remove()

        for idx in range(min(len(dots), total)):
            dot = dots[idx]
            t = self._turns[idx]
            dot.turn_idx = idx
            dot.turn_id = int(t.get("turn_id", idx + 1))
            dot.prompt_text = str(t.get("text", "") or t.get("prompt", "") or "")
            dot.time_str = str(t.get("time", "") or "")
            dot.index = idx + 1
            dot.total = total
            dot.set_active(idx == active_idx)
            dot._build_tooltip()

        new_dots = []
        for idx in range(len(dots), total):
            t = self._turns[idx]
            tid = int(t.get("turn_id", idx + 1))
            prompt = str(t.get("text", "") or t.get("prompt", "") or "")
            t_str = str(t.get("time", "") or "")
            is_active = (idx == active_idx)
            new_dots.append(TimelineDot(
                turn_idx=idx,
                turn_id=tid,
                prompt_text=prompt,
                index=idx + 1,
                total=total,
                time_str=t_str,
                is_active=is_active
            ))
        if new_dots:
            container.mount(*new_dots)

    @on(TimelineDot.Selected)
    def _on_dot_selected(self, msg: TimelineDot.Selected) -> None:
        msg.stop()
        self.set_active_turn_idx(msg.turn_idx)
        self.post_message(self.TurnSelected(msg.turn_idx, msg.turn_id))

    @on(TimelineArrow.Clicked)
    def _on_arrow_clicked(self, msg: TimelineArrow.Clicked) -> None:
        msg.stop()
        self.post_message(self.ScrollRequested(msg.direction))


class BottomStatusBar(Horizontal):
    """1-row status bar under #input-card: quick hints on left, micro gauge + token counter · workdir on right."""

    DEFAULT_CSS = """
    BottomStatusBar {
        width: 100%;
        height: 1;
        background: #000000;
        padding: 0 3 0 3;
        margin: 0;
    }
    #bottom-status-spacer {
        width: 1fr;
        height: 1;
    }
    #bottom-token-counter {
        width: auto;
        height: 1;
        color: #8b949e;
    }
    #bottom-token-counter:hover {
        color: #e6edf3;
    }
    #bottom-status-sep {
        width: auto;
        height: 1;
        color: #484f58;
    }
    #bottom-workdir {
        width: auto;
        height: 1;
        color: #6e7681;
    }
    """

    def __init__(self, workdir: str = "", **kwargs):
        super().__init__(**kwargs)
        self.workdir = str(workdir or "")
        self.current_tokens: int = 0
        self.max_context: int = 128000
        self.threshold_pct: int = 97
        self.fmt_mode: str = "short"
        self.session_in: int = 0
        self.session_out: int = 0
        self._displayed_str: str = ""
        self._target_str: str = ""
        self._last_color: str = ""
        self._roll_dir: int = 1
        self._anim_timer = None

    def compose(self) -> ComposeResult:
        yield Static("", id="bottom-status-spacer")
        yield Static("", id="bottom-token-counter")
        yield Static("  ·  ", id="bottom-status-sep")
        yield Static(self._format_workdir(self.workdir), id="bottom-workdir")

    def on_mount(self) -> None:
        if not self._displayed_str:
            self._target_str = self._build_target_str()
            self._displayed_str = self._target_str
        self._render_counter()

    @staticmethod
    def _format_workdir(workdir: str) -> Text:
        rel = os.path.basename(workdir.rstrip("\\/")) or workdir or "."
        return Text(rel, style="dim #6e7681")

    @staticmethod
    def format_token_count(tokens: int) -> str:
        t = max(0, int(tokens))
        if t >= 1_000_000:
            return f"{t / 1_000_000:.1f}M"
        if t >= 1_000:
            return f"{t / 1_000:.1f}K"
        return str(t)

    def _build_target_str(self) -> str:
        pct = min(100, int(round((self.current_tokens / max(1, self.max_context)) * 100)))
        if self.fmt_mode == "percent":
            return f"{pct}%"
        if self.fmt_mode == "session":
            in_s = self.format_token_count(self.session_in)
            out_s = self.format_token_count(self.session_out)
            return f"{in_s} in / {out_s} out ({pct}%)"
        return f"{self.format_token_count(self.current_tokens)} ({pct}%)"

    def _current_color(self) -> str:
        pct = min(100, int(round((self.current_tokens / max(1, self.max_context)) * 100)))
        warn_at = max(1, int(self.threshold_pct * 0.8))
        if pct >= self.threshold_pct:
            return "bold #f85149"
        if pct >= warn_at:
            return "bold #d29922"
        return "#8b949e"

    def set_workdir(self, workdir: str) -> None:
        w = str(workdir or "")
        if w == self.workdir:
            return
        self.workdir = w
        try:
            self.query_one("#bottom-workdir", Static).update(self._format_workdir(self.workdir))
        except Exception:
            pass

    def set_tokens(
        self,
        tokens: int,
        max_context: int = 128000,
        threshold_pct: int = 97,
        fmt_mode: str = "short",
        session_in: int = 0,
        session_out: int = 0,
        animate: bool = True,
    ) -> None:
        prev_tokens = self.current_tokens
        self.current_tokens = max(0, int(tokens))
        self.max_context = max(1, int(max_context))
        self.threshold_pct = max(50, min(99, int(threshold_pct or 97)))
        self.fmt_mode = str(fmt_mode or "short").lower()
        self.session_in = max(0, int(session_in))
        self.session_out = max(0, int(session_out))

        new_target = self._build_target_str()
        new_color = self._current_color()
        if new_target == self._target_str and new_color == self._last_color:
            return

        self._roll_dir = 1 if self.current_tokens >= prev_tokens else -1
        self._target_str = new_target
        self._last_color = new_color

        if not animate or not self.is_mounted or not self._displayed_str:
            self._displayed_str = new_target
            self._stop_anim()
            self._render_counter()
            return

        # If template (non-digit characters / length) changed, seed digits 2 steps behind
        if len(self._displayed_str) != len(new_target) or any(
            (a.isdigit() != b.isdigit()) or (not a.isdigit() and a != b)
            for a, b in zip(self._displayed_str, new_target)
        ):
            seeded = []
            for ch in new_target:
                if ch.isdigit():
                    d = (int(ch) - 2 * self._roll_dir) % 10
                    seeded.append(str(d))
                else:
                    seeded.append(ch)
            self._displayed_str = "".join(seeded)
            self._render_counter()

        if self._displayed_str == self._target_str:
            self._stop_anim()
            self._render_counter()
            return

        if self._anim_timer is None:
            try:
                self._anim_timer = self.set_interval(0.065, self._tick_anim)
            except Exception:
                self._displayed_str = self._target_str
                self._render_counter()

    def _stop_anim(self) -> None:
        if self._anim_timer is not None:
            try:
                self._anim_timer.stop()
            except Exception:
                pass
            self._anim_timer = None

    def _tick_anim(self) -> None:
        if self._displayed_str == self._target_str or len(self._displayed_str) != len(self._target_str):
            self._displayed_str = self._target_str
            self._stop_anim()
            self._render_counter()
            return

        next_chars = []
        changed = False
        for cur_c, tgt_c in zip(self._displayed_str, self._target_str):
            if cur_c == tgt_c:
                next_chars.append(cur_c)
            elif cur_c.isdigit() and tgt_c.isdigit():
                d = (int(cur_c) + self._roll_dir) % 10
                next_chars.append(str(d))
                changed = True
            else:
                next_chars.append(tgt_c)
                changed = True

        self._displayed_str = "".join(next_chars)
        self._render_counter()
        if not changed or self._displayed_str == self._target_str:
            self._displayed_str = self._target_str
            self._stop_anim()

    def _render_counter(self) -> None:
        color = self._last_color or self._current_color()
        txt = self._displayed_str or self._target_str or self._build_target_str()
        try:
            self.query_one("#bottom-token-counter", Static).update(Text(txt, style=color))
        except Exception:
            pass

    @on(events.Click, "#bottom-token-counter")
    def _on_counter_click(self, event: events.Click) -> None:
        event.stop()
        app = getattr(self, "app", None)
        if app and hasattr(app, "_cmd_context"):
            app._cmd_context()
