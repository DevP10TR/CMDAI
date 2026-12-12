"""Full-screen Minimalist Usage & Activity Screen for CMDAI (/usage)."""

import time
from typing import Any, Dict, List, Optional

from rich.markup import escape
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from ...core.usage_stats import (
    compute_usage_stats,
    format_compact_tokens,
    format_duration,
    render_big_tokens,
    render_year_heatmap_rich,
)


class _UsageButton(Button):
    """Flat tab/arrow button that never grabs focus highlight on click."""

    can_focus = False


class _SectionDot(Static):
    """Clickable navigation dot for the Details tab left rail (matching chat TimelineRail)."""

    def __init__(self, section_idx: int, section_id: str, label: str, total: int, **kwargs):
        super().__init__("●", **kwargs)
        self.section_idx = section_idx
        self.section_id = section_id
        self.tooltip = Text.from_markup(
            f"[bold #e6edf3]{escape(label)}[/]\n\n[dim #8b949e]{section_idx + 1} of {total}[/]"
        )

    def set_active(self, active: bool) -> None:
        self.set_class(active, "is-active")

    def on_click(self, event: events.Click) -> None:
        event.stop()
        scr = self.screen
        if hasattr(scr, "jump_to_section"):
            scr.jump_to_section(self.section_idx)


class UsageModal(ModalScreen[None]):
    """Full-screen minimalist usage analytics with Overview & Details button tabs."""

    CSS = """
    UsageModal {
        width: 100%;
        height: 100%;
        background: #000000;
    }
    #usage-screen {
        width: 100%;
        height: 100%;
        background: #000000;
        padding: 0;
    }
    #usage-topbar {
        width: 100%;
        height: 1;
        background: #0d1117;
    }
    .usage-tab-btn {
        width: 1fr;
        height: 1;
        min-height: 1;
        border: none !important;
        background: #0d1117;
        color: #8b949e;
        padding: 0 2;
    }
    .usage-tab-btn:hover {
        background: #161b22;
        color: #e6edf3;
    }
    .usage-tab-btn:focus,
    .usage-tab-btn.-active {
        background: #0d1117;
        color: #8b949e;
        text-style: none;
    }
    .usage-tab-btn.is-active,
    .usage-tab-btn.is-active:focus,
    .usage-tab-btn.is-active:hover,
    .usage-tab-btn.is-active.-active {
        background: #1c2430;
        color: #79c0ff;
        text-style: bold;
    }

    /* Overview tab */
    #usage-overview-box {
        width: 100%;
        height: 1fr;
        align: center middle;
    }
    #usage-big-tokens {
        width: auto;
        height: auto;
        content-align: center middle;
    }
    #usage-big-subtitle {
        width: auto;
        height: 1;
        color: #6e7681;
        margin-top: 1;
        margin-bottom: 1;
    }
    #usage-heatmap {
        width: auto;
        height: auto;
        margin: 1 0;
    }
    #usage-overview-stats {
        width: 100%;
        max-width: 108;
        height: auto;
        margin-top: 2;
        align: center middle;
    }
    .usage-ov-col {
        width: 1fr;
        height: 2;
        content-align: center middle;
        text-align: center;
    }

    /* Details tab: pure black background + left dot rail + rich sections */
    #usage-details-row {
        width: 100%;
        height: 1fr;
        background: #000000;
        display: none;
    }
    #usage-section-rail {
        width: 2;
        height: 100%;
        background: #000000;
        align: center middle;
        padding: 0;
        margin: 0;
    }
    .usage-rail-dot {
        width: 100%;
        height: 1;
        text-align: center;
        color: #484f58;
        margin: 0;
        padding: 0;
    }
    .usage-rail-dot:hover {
        color: #8b949e;
    }
    .usage-rail-dot.is-active,
    .usage-rail-dot.is-active:hover {
        color: #ffffff;
        text-style: bold;
    }
    #usage-details-scroll {
        width: 1fr;
        height: 100%;
        background: #000000;
        align: center top;
        padding: 1 3 0 3;
        scrollbar-size-vertical: 0;
    }
    #usage-details-inner {
        width: 100%;
        max-width: 114;
        height: auto;
    }
    #usage-details-hero {
        width: 100%;
        height: auto;
        align: center top;
        margin-bottom: 2;
    }
    #usage-details-big-tokens {
        width: auto;
        height: auto;
        content-align: center middle;
    }
    .usage-sec-title {
        width: 100%;
        height: auto;
        color: #e6edf3;
        text-style: bold;
        margin-top: 2;
        margin-bottom: 1;
    }
    #sec-title-summary {
        margin-top: 0;
    }
    .usage-sec-body {
        width: 100%;
        height: auto;
        margin-bottom: 1;
    }

    /* Bottom bar: centered date at the bottom, zero extra margin */
    #usage-bottombar {
        width: 100%;
        height: 1;
        padding: 0;
        align: center middle;
    }
    .usage-year-arrow {
        height: 1;
        min-height: 1;
        width: 3;
        min-width: 3;
        border: none !important;
        padding: 0 1;
        background: transparent;
        color: #8b949e;
    }
    .usage-year-arrow:hover {
        background: #161b22;
        color: #ffffff;
    }
    #usage-date-range {
        width: auto;
        height: 1;
        color: #8b949e;
        padding: 0 1;
    }
    """

    BINDINGS = [
        Binding("escape", "close", "Close", priority=True),
        Binding("tab", "toggle_tab", "Switch Tab", show=False),
        Binding("1", "tab_overview", "Overview", show=False),
        Binding("2", "tab_details", "Details", show=False),
        Binding("left", "prev_year", "Previous Year", show=False),
        Binding("right", "next_year", "Next Year", show=False),
    ]

    _SECTIONS = [
        ("sec-title-summary", "Summary"),
        ("sec-title-models", "Models"),
        ("sec-title-monthly", "Monthly"),
        ("sec-title-weekdays", "By Day of Week"),
        ("sec-title-sessions", "Top Sessions"),
    ]

    def __init__(
        self,
        sessions_dir: str,
        settings: Any = None,
        initial_tab: str = "overview",
        initial_year: Optional[int] = None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self.sessions_dir = sessions_dir
        self.settings = settings
        self.active_tab: str = "details" if str(initial_tab).lower() in ("details", "models") else "overview"
        self.selected_year: Optional[int] = initial_year
        self._available_years: List[int] = []
        self._data: Dict[str, Any] = {}
        self._active_section_idx: int = 0
        self._nav_target_idx: Optional[int] = None
        self._nav_time: float = 0.0
        self._nav_settled_y: Optional[float] = None

    def compose(self) -> ComposeResult:
        with Vertical(id="usage-screen"):
            with Horizontal(id="usage-topbar"):
                yield _UsageButton("Overview", id="usage-tab-overview", classes="usage-tab-btn")
                yield _UsageButton("Details", id="usage-tab-details", classes="usage-tab-btn")

            with Vertical(id="usage-overview-box"):
                yield Static("", id="usage-big-tokens")
                yield Static("T O K E N S", id="usage-big-subtitle")
                yield Static("", id="usage-heatmap")
                with Horizontal(id="usage-overview-stats"):
                    yield Static("", id="usage-ov-streak", classes="usage-ov-col")
                    yield Static("", id="usage-ov-days", classes="usage-ov-col")
                    yield Static("", id="usage-ov-sessions", classes="usage-ov-col")
                    yield Static("", id="usage-ov-tools", classes="usage-ov-col")
                    yield Static("", id="usage-ov-speed", classes="usage-ov-col")

            with Horizontal(id="usage-details-row"):
                with Vertical(id="usage-section-rail"):
                    total_sec = len(self._SECTIONS)
                    for idx, (sec_id, sec_lbl) in enumerate(self._SECTIONS):
                        dot = _SectionDot(idx, sec_id, sec_lbl, total_sec, id=f"usage-dot-{idx}", classes="usage-rail-dot")
                        yield dot
                with VerticalScroll(id="usage-details-scroll"):
                    with Vertical(id="usage-details-inner"):
                        with Vertical(id="usage-details-hero"):
                            yield Static("", id="usage-details-big-tokens")
                        yield Static("Summary", id="sec-title-summary", classes="usage-sec-title")
                        yield Static("", id="usage-summary-body", classes="usage-sec-body")

                        yield Static("Models", id="sec-title-models", classes="usage-sec-title")
                        yield Static("", id="usage-models-body", classes="usage-sec-body")

                        yield Static("Monthly Activity", id="sec-title-monthly", classes="usage-sec-title")
                        yield Static("", id="usage-monthly-body", classes="usage-sec-body")

                        yield Static("Weekday Habits", id="sec-title-weekdays", classes="usage-sec-title")
                        yield Static("", id="usage-weekdays-body", classes="usage-sec-body")

                        yield Static("Top Sessions", id="sec-title-sessions", classes="usage-sec-title")
                        yield Static("", id="usage-sessions-body", classes="usage-sec-body")

            with Horizontal(id="usage-bottombar"):
                yield _UsageButton("‹", id="usage-year-prev", classes="usage-year-arrow")
                yield Static("", id="usage-date-range")
                yield _UsageButton("›", id="usage-year-next", classes="usage-year-arrow")

    def on_mount(self) -> None:
        self._reload_and_render()
        self._set_active_dot(0)
        self.set_interval(0.15, self._sync_active_dot_on_scroll)

    def on_resize(self) -> None:
        if self.is_mounted and self._data:
            self._render_heatmap()
            self._render_details()

    def _heatmap_max_weeks(self) -> int:
        try:
            sw = int(getattr(self.app.size, "width", 120) or 120)
        except Exception:
            sw = 120
        avail = max(36, sw - 10)
        return max(12, min(53, (avail - 4) // 2))

    def _reload_and_render(self) -> None:
        self._data = compute_usage_stats(
            self.sessions_dir,
            year=self.selected_year,
            settings=self.settings,
        )
        self.selected_year = int(self._data.get("selected_year") or 2026)
        self._available_years = list(self._data.get("available_years") or [self.selected_year])
        self._sync_controls()
        self._render_overview()
        self._render_details()

    def _sync_controls(self) -> None:
        self.query_one("#usage-tab-overview", Button).set_class(self.active_tab == "overview", "is-active")
        self.query_one("#usage-tab-details", Button).set_class(self.active_tab == "details", "is-active")

        ov_box = self.query_one("#usage-overview-box", Vertical)
        det_row = self.query_one("#usage-details-row", Horizontal)
        if self.active_tab == "overview":
            ov_box.styles.display = "block"
            det_row.styles.display = "none"
        else:
            ov_box.styles.display = "none"
            det_row.styles.display = "block"

        multi_year = len(self._available_years) > 1
        self.query_one("#usage-year-prev", Button).styles.display = "block" if multi_year else "none"
        self.query_one("#usage-year-next", Button).styles.display = "block" if multi_year else "none"

    def _render_heatmap(self) -> None:
        yr = int(self._data.get("selected_year") or 2026)
        hm = render_year_heatmap_rich(
            yr,
            self._data.get("daily_tokens") or {},
            daily_sessions=self._data.get("daily_sessions") or {},
            max_weeks=self._heatmap_max_weeks(),
        )
        self.query_one("#usage-heatmap", Static).update(hm)

    def _render_overview(self) -> None:
        d = self._data
        self.query_one("#usage-date-range", Static).update(str(d.get("bottom_date_label") or ""))

        tot_lbl = format_compact_tokens(d.get("total_tokens", 0))
        self.query_one("#usage-big-tokens", Static).update(render_big_tokens(tot_lbl))

        self._render_heatmap()

        best_s = int(d.get("best_streak", 0) or 0)
        act_days = int(d.get("active_days", 0) or 0)
        yr_days = int(d.get("year_total_days", 365) or 365)
        sessions_cnt = int(d.get("sessions_count", 0) or 0)
        tools_run = int(d.get("tools_run", 0) or 0)
        avg_spd = float(d.get("avg_tok_s", 0.0) or 0.0)
        spd_lbl = f"{avg_spd:.1f}/s" if avg_spd > 0 else "—"

        self.query_one("#usage-ov-streak", Static).update(
            f"[bold #ffffff]{best_s} days[/]\n[#6e7681]best streak[/]"
        )
        self.query_one("#usage-ov-days", Static).update(
            f"[bold #ffffff]{act_days} / {yr_days}[/]\n[#6e7681]active days[/]"
        )
        self.query_one("#usage-ov-sessions", Static).update(
            f"[bold #ffffff]{sessions_cnt:,}[/]\n[#6e7681]sessions[/]"
        )
        self.query_one("#usage-ov-tools", Static).update(
            f"[bold #ffffff]{tools_run:,}[/]\n[#6e7681]tool calls[/]"
        )
        self.query_one("#usage-ov-speed", Static).update(
            f"[bold #ffffff]{spd_lbl}[/]\n[#6e7681]avg speed[/]"
        )

    def _details_inner_width(self) -> int:
        try:
            sw = int(getattr(self.app.size, "width", 120) or 120)
        except Exception:
            sw = 120
        return max(68, min(114, sw - 10))

    @staticmethod
    def _section_heading(title: str, width: int) -> Text:
        t = Text(no_wrap=True)
        t.append(title, style="bold #79c0ff")
        rule_len = max(6, width - len(title) - 2)
        t.append("  " + ("─" * rule_len), style="#21262d")
        return t

    def _render_details(self) -> None:
        d = self._data
        avail_w = self._details_inner_width()
        yr = d.get("selected_year") or ""

        heading_map = {
            "#sec-title-summary": "Summary",
            "#sec-title-models": "Models",
            "#sec-title-monthly": "Monthly Activity",
            "#sec-title-weekdays": f"By Day of Week ({yr})",
            "#sec-title-sessions": "Top Sessions",
        }
        for sel, lbl in heading_map.items():
            self.query_one(sel, Static).update(self._section_heading(lbl, avail_w))

        # 0. Centered total TOKENS hero at top of Details
        tot_lbl = format_compact_tokens(d.get("total_tokens", 0))
        self.query_one("#usage-details-big-tokens", Static).update(render_big_tokens(tot_lbl))

        # 1. Summary: 4 minimalist KPI rows + I/O ratio bar (no prices/currency)
        in_tok = format_compact_tokens(d.get("tokens_in", 0))
        out_tok = format_compact_tokens(d.get("tokens_out", 0))
        cached_tok = format_compact_tokens(d.get("tokens_cached", 0))
        reas_tok = format_compact_tokens(d.get("tokens_reasoning", 0))
        in_pct = float(d.get("input_pct", 0.0) or 0.0)
        out_pct = float(d.get("output_pct", 0.0) or 0.0)
        avg_per_ses = format_compact_tokens(d.get("avg_tokens_per_session", 0))
        fav = str(d.get("favorite_model") or "—")[:21]
        best_day = str(d.get("most_active_day") or "—")
        best_day_tok = int(d.get("most_active_day_tokens") or 0)
        best_day_lbl = f"{best_day} ({format_compact_tokens(best_day_tok)})" if best_day_tok > 0 else best_day
        long_dur = format_duration(d.get("longest_session_secs", 0))
        act_days = int(d.get("active_days", 0) or 0)
        yr_days = int(d.get("year_total_days", 365) or 365)
        best_s = int(d.get("best_streak", 0) or 0)
        curr_s = int(d.get("current_streak", 0) or 0)
        tools_run = int(d.get("tools_run", 0) or 0)
        msg_cnt = int(d.get("messages_count", 0) or 0)
        avg_spd = float(d.get("avg_tok_s", 0.0) or 0.0)
        spd_lbl = f"{avg_spd:.1f}/s" if avg_spd > 0 else "—"
        ses_cnt = int(d.get("sessions_count", 0) or 0)

        col_w = max(18, min(28, avail_w // 4))
        sum_txt = Text(no_wrap=True)
        kpi_rows = [
            [
                (in_tok, "input tokens", "#79c0ff"),
                (out_tok, "output tokens", "#a5d6ff"),
                (cached_tok, "cached tokens", "#ffffff"),
                (reas_tok, "reasoning tokens", "#ffffff"),
            ],
            [
                (f"{ses_cnt:,}", "sessions", "#ffffff"),
                (f"{act_days} / {yr_days}", "active days", "#ffffff"),
                (f"{best_s} days", "best streak", "#ffffff"),
                (f"{curr_s} days", "current streak", "#ffffff"),
            ],
            [
                (fav, "favorite model", "#79c0ff"),
                (best_day_lbl, "most active day", "#ffffff"),
                (long_dur, "longest session", "#ffffff"),
                (spd_lbl, "avg speed", "#ffffff"),
            ],
            [
                (f"{tools_run:,}", "tool calls", "#ffffff"),
                (avg_per_ses, "avg / session", "#ffffff"),
                (f"{msg_cnt:,}", "messages", "#ffffff"),
            ],
        ]
        for row_cols in kpi_rows:
            for val, _lbl, color in row_cols:
                v_str = str(val)[: max(8, col_w - 2)]
                sum_txt.append(f"{v_str:<{col_w}}", style=f"bold {color}")
            sum_txt.append("\n")
            for _val, lbl, _color in row_cols:
                sum_txt.append(f"{lbl:<{col_w}}", style="#6e7681")
            sum_txt.append("\n\n")

        # Input vs Output split bar
        bar_io_w = max(28, min(68, avail_w - 44))
        in_fill = max(1 if in_pct > 0 else 0, int(round((in_pct / 100.0) * bar_io_w)))
        in_fill = min(bar_io_w, in_fill)
        out_fill = max(0, bar_io_w - in_fill)
        sum_txt.append("█" * in_fill, style="#58a6ff")
        sum_txt.append("█" * out_fill, style="#a5d6ff")
        sum_txt.append(f"  Input {in_tok} ({in_pct:.0f}%)", style="#8b949e")
        sum_txt.append(f" · Output {out_tok} ({out_pct:.0f}%)", style="#8b949e")
        self.query_one("#usage-summary-body", Static).update(sum_txt)

        # 2. Models (wide bars, strictly single-line rows so tok/s never wraps)
        models: List[Dict[str, Any]] = d.get("models") or []
        m_txt = Text(no_wrap=True)
        if not models:
            m_txt.append("  No model usage recorded for this year.", style="dim #8b949e")
        else:
            name_w = 26
            bar_w = max(16, min(42, avail_w - 64))
            for idx, m in enumerate(models[:20], 1):
                m_name = str(m.get("name") or "Unknown")
                if len(m_name) > name_w - 1:
                    m_name = m_name[: name_w - 2] + "…"
                pct = float(m.get("pct") or 0.0)
                filled = max(1 if m.get("total_tokens", 0) > 0 else 0, int(round((pct / 100.0) * bar_w)))
                filled = min(bar_w, filled)
                tok_lbl = format_compact_tokens(m.get("total_tokens", 0))
                ses_n = int(m.get("sessions", 0) or 0)
                sp = float(m.get("avg_tok_s") or 0.0)
                sp_str = f" · {sp:.1f} tok/s" if sp > 0 else ""

                m_txt.append(f"  {idx:>2}. ", style="#6e7681")
                m_txt.append(f"{m_name:<{name_w}}", style="bold #e6edf3" if idx == 1 else "#e6edf3")
                m_txt.append("█" * filled, style="#58a6ff" if idx == 1 else "#254e82")
                m_txt.append("░" * (bar_w - filled), style="#161b22")
                m_txt.append(f" {pct:>4.0f}%  ", style="bold #79c0ff" if idx == 1 else "#8b949e")
                m_txt.append(f"{tok_lbl:<6} · {ses_n:>3} ses{sp_str}", style="#8b949e")
                if idx < min(20, len(models)):
                    m_txt.append("\n")
        self.query_one("#usage-models-body", Static).update(m_txt)

        # 3. Monthly Activity (wide bars)
        monthly: List[Dict[str, Any]] = d.get("monthly") or []
        mon_txt = Text(no_wrap=True)
        bar_m = max(24, min(62, avail_w - 38))
        for idx, item in enumerate(monthly):
            pct = float(item.get("pct") or 0.0)
            filled = max(1 if item.get("tokens", 0) > 0 else 0, int(round((pct / 100.0) * bar_m)))
            filled = min(bar_m, filled)
            tok_lbl = format_compact_tokens(item.get("tokens", 0))
            ses_n = int(item.get("sessions", 0) or 0)
            act_d = int(item.get("active_days", 0) or 0)
            mon_txt.append(f"  {item['label']:<5} ", style="#8b949e")
            mon_txt.append("█" * filled, style="#58a6ff")
            mon_txt.append("░" * (bar_m - filled), style="#161b22")
            mon_txt.append(f"  {tok_lbl:<7} · {ses_n:>3} ses · {act_d}d", style="#8b949e" if ses_n else "#484f58")
            if idx < len(monthly) - 1:
                mon_txt.append("\n")
        self.query_one("#usage-monthly-body", Static).update(mon_txt)

        # 4. By Day of Week (all sessions across selected year)
        weekdays: List[Dict[str, Any]] = d.get("weekdays") or []
        wd_txt = Text(no_wrap=True)
        for idx, item in enumerate(weekdays):
            pct = float(item.get("pct") or 0.0)
            filled = max(1 if item.get("tokens", 0) > 0 else 0, int(round((pct / 100.0) * bar_m)))
            filled = min(bar_m, filled)
            tok_lbl = format_compact_tokens(item.get("tokens", 0))
            ses_n = int(item.get("sessions", 0) or 0)
            wd_txt.append(f"  {item['label']:<5} ", style="#8b949e")
            wd_txt.append("█" * filled, style="#79c0ff")
            wd_txt.append("░" * (bar_m - filled), style="#161b22")
            wd_txt.append(f"  {tok_lbl:<7} · {ses_n:>3} ses", style="#8b949e" if ses_n else "#484f58")
            if idx < len(weekdays) - 1:
                wd_txt.append("\n")
        self.query_one("#usage-weekdays-body", Static).update(wd_txt)

        # 5. Top Sessions
        top_ses: List[Dict[str, Any]] = d.get("top_sessions") or []
        ts_txt = Text(no_wrap=True)
        if not top_ses:
            ts_txt.append("  No sessions recorded for this year.", style="dim #8b949e")
        else:
            title_w = max(28, min(48, avail_w - 50))
            for idx, s in enumerate(top_ses, 1):
                title = str(s.get("title") or "Session")
                if len(title) > title_w - 1:
                    title = title[: title_w - 2] + "…"
                mod = str(s.get("model") or "")
                if len(mod) > 20:
                    mod = mod[:19] + "…"
                tok_lbl = format_compact_tokens(s.get("total_tokens", 0))
                dur_lbl = format_duration(s.get("duration_secs", 0))
                ts_txt.append(f"  {idx:>2}. ", style="#6e7681")
                ts_txt.append(f"{title:<{title_w}}", style="#e6edf3")
                ts_txt.append(f" {s.get('date', ''):<7}", style="#6e7681")
                ts_txt.append(f" {mod:<21}", style="#79c0ff")
                ts_txt.append(f" {tok_lbl:<7} · {dur_lbl}", style="#8b949e")
                if idx < len(top_ses):
                    ts_txt.append("\n")
        self.query_one("#usage-sessions-body", Static).update(ts_txt)

    def _set_active_dot(self, idx: int) -> None:
        self._active_section_idx = max(0, min(len(self._SECTIONS) - 1, int(idx)))
        for i in range(len(self._SECTIONS)):
            try:
                self.query_one(f"#usage-dot-{i}", _SectionDot).set_active(i == self._active_section_idx)
            except Exception:
                pass

    def jump_to_section(self, idx: int) -> None:
        if self.active_tab != "details":
            return
        idx = max(0, min(len(self._SECTIONS) - 1, int(idx)))
        self._nav_target_idx = idx
        self._nav_time = time.time()
        self._nav_settled_y = None
        self._set_active_dot(idx)
        sec_id = self._SECTIONS[idx][0]
        try:
            scroll = self.query_one("#usage-details-scroll", VerticalScroll)
            if idx == 0:
                scroll.scroll_to(y=0, animate=False, immediate=True)
            elif idx == len(self._SECTIONS) - 1:
                max_y = float(getattr(scroll, "max_scroll_y", 0) or 0)
                scroll.scroll_to(y=max_y, animate=False, immediate=True)
            else:
                target = self.query_one(f"#{sec_id}", Static)
                scroll.scroll_to_widget(target, animate=False, top=True)
        except Exception:
            pass

    def _sync_active_dot_on_scroll(self) -> None:
        if not self.is_mounted or self.active_tab != "details":
            return
        try:
            scroll = self.query_one("#usage-details-scroll", VerticalScroll)
            cur_y = float(getattr(scroll, "scroll_y", 0) or 0)
            if self._nav_target_idx is not None:
                if getattr(scroll, "is_scrolling", False) or (time.time() - self._nav_time) < 0.6:
                    return
                if self._nav_settled_y is None:
                    self._nav_settled_y = cur_y
                    return
                if abs(cur_y - self._nav_settled_y) <= 1.5:
                    return
                self._nav_target_idx = None
                self._nav_settled_y = None

            max_y = float(getattr(scroll, "max_scroll_y", 0) or 0)
            if cur_y <= 1.0:
                best_idx = 0
            elif max_y > 2.0 and cur_y >= max_y - 1.5:
                best_idx = len(self._SECTIONS) - 1
            else:
                best_idx = 0
                best_dist = float("inf")
                for i, (sec_id, _lbl) in enumerate(self._SECTIONS):
                    w = self.query_one(f"#{sec_id}", Static)
                    vy = getattr(getattr(w, "virtual_region", None), "y", None)
                    if vy is None:
                        vy = getattr(getattr(w, "region", None), "y", None)
                    if vy is not None:
                        dist = abs(float(vy) - cur_y)
                        if dist < best_dist:
                            best_dist = dist
                            best_idx = i
            if best_idx != self._active_section_idx:
                self._set_active_dot(best_idx)
        except Exception:
            pass

    @on(Button.Pressed)
    def on_usage_button_pressed(self, event: Button.Pressed) -> None:
        bid = str(event.button.id or "")
        if bid == "usage-tab-overview":
            self.action_tab_overview()
        elif bid == "usage-tab-details":
            self.action_tab_details()
        elif bid == "usage-year-prev":
            self.action_prev_year()
        elif bid == "usage-year-next":
            self.action_next_year()

    def action_tab_overview(self) -> None:
        if self.active_tab != "overview":
            self.active_tab = "overview"
            self._sync_controls()

    def action_tab_details(self) -> None:
        if self.active_tab != "details":
            self.active_tab = "details"
            self._sync_controls()

    def action_toggle_tab(self) -> None:
        self.active_tab = "details" if self.active_tab == "overview" else "overview"
        self._sync_controls()

    def action_prev_year(self) -> None:
        if len(self._available_years) <= 1 or self.selected_year not in self._available_years:
            return
        idx = self._available_years.index(self.selected_year)
        if idx > 0:
            self.selected_year = self._available_years[idx - 1]
            self._reload_and_render()

    def action_next_year(self) -> None:
        if len(self._available_years) <= 1 or self.selected_year not in self._available_years:
            return
        idx = self._available_years.index(self.selected_year)
        if idx < len(self._available_years) - 1:
            self.selected_year = self._available_years[idx + 1]
            self._reload_and_render()

    def action_close(self) -> None:
        self.dismiss(None)
