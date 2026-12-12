"""Live tool streaming indicator widget."""

from __future__ import annotations

import os
import re
import time
from typing import Optional

from rich.text import Text
from textual import events
from textual.containers import Vertical
from textual.widgets import Static

from ...core.live_code import canonical_tool_name as _canonical_tool_name


class LiveToolIndicator(Vertical):
    """Live tool indicator while a tool is being generated/streamed.
    Expandable on click to stream live tool content / arguments in real time."""

    DEFAULT_CSS = """
    LiveToolIndicator {
        width: 100%;
        height: auto;
        margin: 0 0 1 0;
        display: none;
    }
    LiveToolIndicator .live-tool-details {
        width: 100%;
        height: auto;
        padding: 1 2;
        margin-top: 1;
        margin-bottom: 1;
        background: #0d1117;
        overflow-x: hidden;
        text-wrap: nowrap;
        text-overflow: clip;
        display: none;
    }
    """

    DOT_SPINNERS = ["●", "●", "○", "○"]

    def __init__(self, **kwargs):
        super().__init__(classes="live-tool-indicator", **kwargs)
        self.tool_name: str = ""
        self.target: str = ""
        self.live_text: str = ""
        self.is_expanded: bool = False
        self._user_toggled: bool = False
        self._spinner_idx: int = 0
        self.header_widget = Static("", classes="tool-header")
        self.details_widget = Static("", classes="live-tool-details")
        self._target_code: str = ""
        self._displayed_code: str = ""
        self._typewriter_timer = None
        self.start_time: Optional[float] = None

    def compose(self):
        yield self.header_widget
        yield self.details_widget

    def _extract_code(self, raw: str) -> str:
        text = str(raw or "")
        code_to_show = text.strip()
        if code_to_show.startswith(("{", "[")):
            from ...core.live_code import extract_code_from_tool_args

            extracted = extract_code_from_tool_args(text)
            if extracted is not None:
                code_to_show = extracted
        return code_to_show

    def update_state(self, tool_name: str, target: str = "", live_text: str = "", spinner_idx: int = 0) -> None:
        tool_name = _canonical_tool_name(tool_name)
        if self.tool_name and self.tool_name.lower() != tool_name.lower():
            self._user_toggled = False
            self._displayed_code = ""
        if self.start_time is None:
            self.start_time = time.time()
        self.tool_name = tool_name
        if not target and live_text:
            KEY_PAT = r'(?:\\?"?(?:TargetFile|target_file|targetfile|filePath|filepath|file_path|filename|file_name|dest|destination|file|path|cmd|command|commandLine|command_line|url|query)\\?"?)'
            m = re.search(KEY_PAT + r'\s*[:=]\s*(?:\\?["\']([^"\'\r\n}>]+)(?:\\?["\'])?|([^"\'\s,}>]+))', live_text, flags=re.IGNORECASE)
            if not m:
                m = re.search(r'<(?:TargetFile|target_file|targetfile|filePath|filepath|file_path|filename|file_name|file|path|dest)>([^<>\r\n]+)', live_text, flags=re.IGNORECASE)
            if m:
                raw_tgt = m.group(1) or (m.group(2) if len(m.groups()) > 1 else "")
                target = raw_tgt.replace('\\\\', '\\').replace('\\/', '/').strip('"\'\\')
            elif tool_name.lower() in ("write", "edit", "read"):
                first_line = live_text.strip().splitlines()[0].strip() if live_text.strip() else ""
                if ("." in first_line or "/" in first_line or "\\" in first_line) and len(first_line) < 100:
                    if not any(k in first_line for k in ("(", ")", ";", "=", "{", "}", "[", "]", ":", "<", ">", '"', "'", "import", "def", "class", "from", "//", "/*", "print", "console", "return", "function", "var", "let", "const")):
                        target = first_line
                elif "<!doctype html" in live_text.lower() or "<html" in live_text.lower():
                    target = "index.html"

        if target and tool_name.lower() in ("write", "edit", "read"):
            try:
                app = getattr(self, "app", None)
                wdir = getattr(app, "workdir", "") if app else ""
                if wdir and not os.path.isabs(target):
                    target = os.path.normpath(os.path.join(wdir, target))
            except Exception:
                pass

        if target and target.startswith("(in "):
            target = ""
        self.target = target
        if live_text:
            self.live_text = live_text
            new_code = self._extract_code(live_text)
            self._target_code = new_code
            self._displayed_code = new_code
        self._spinner_idx = spinner_idx

        auto_expand_write = True
        try:
            app = getattr(self, "app", None)
            ui_cfg = (app.settings.config.get("ui") or {}) if (app and getattr(app, "settings", None)) else {}
            auto_expand_write = bool(ui_cfg.get("auto_expand_write", True))
        except Exception:
            pass

        if not self._user_toggled:
            if tool_name.lower() == "write" and auto_expand_write:
                self.is_expanded = True
                self.details_widget.styles.display = "block"
            else:
                self.is_expanded = False
                self.details_widget.styles.display = "none"

        self._update_display(update_details=True)
        app = getattr(self, "app", None)
        if self.is_expanded and app and hasattr(app, "_scroll_chat_to_end_if_enabled"):
            app._scroll_chat_to_end_if_enabled()
        now = time.time()
        if now - float(getattr(self, "_last_tok_bar_ts", 0.0) or 0.0) >= 0.2:
            self._last_tok_bar_ts = now
            if app and hasattr(app, "_update_bottom_token_bar"):
                app._update_bottom_token_bar()

    def set_spinner_idx(self, idx: int) -> None:
        self._spinner_idx = idx
        self._update_display(update_details=False)

    def _update_display(self, update_details: bool = True) -> None:
        tl_lower = self.tool_name.lower() if self.tool_name else ""
        code_preview = (self._displayed_code or self._target_code or "").strip()
        has_real_code = bool(code_preview) and not code_preview.lower().startswith(("(writing", "(streaming"))
        if not self.tool_name or (tl_lower in ("edit", "read") and not self.target) or (tl_lower == "write" and not self.target and not has_real_code):
            self.styles.display = "none"
            return
        self.styles.display = "block"
        frame = self.DOT_SPINNERS[self._spinner_idx % len(self.DOT_SPINNERS)]
        from ...agent.render import render_tool_header
        elapsed_s = (time.time() - self.start_time) if self.start_time else None
        t = render_tool_header(
            self.tool_name,
            self.target,
            is_expanded=self.is_expanded,
            is_running=True,
            spinner_frame=frame,
            elapsed_s=elapsed_s,
        )
        try:
            self.header_widget.update(t)
        except Exception:
            pass
        if update_details and self.is_expanded:
            self._render_details(self._displayed_code if self._displayed_code else self._target_code)

    def _render_details(self, code_to_show: Optional[str] = None) -> None:
        if code_to_show is None:
            code_to_show = self._displayed_code if self._displayed_code else self._target_code
        if not code_to_show and self.live_text:
            code_to_show = self._extract_code(self.live_text)
        if not code_to_show:
            txt = Text(no_wrap=True)
            txt.append("  (generating...)\n", style="dim #8b949e")
            try:
                self.details_widget.update(txt)
            except Exception:
                pass
            return

        lines = str(code_to_show).splitlines()
        txt = Text(no_wrap=True)
        for idx, line in enumerate(lines, 1):
            clean_l = str(line).replace("\t", "    ")
            txt.append(f"  {idx:>4}    ", style="#484f58")
            txt.append(f"{clean_l}\n", style="#e6edf3")
        try:
            self.details_widget.update(txt)
        except Exception:
            pass

    def on_click(self, event: events.Click) -> None:
        if (self.tool_name or "").lower() in ("subagent", "spawn_subagent", "task"):
            try:
                from .cards import AssistantTurnCard
                card = next((a for a in self.ancestors if isinstance(a, AssistantTurnCard)), None)
                blocks = list(getattr(card, "tool_blocks", []) or []) if card else []
                cand = next((b for b in reversed(blocks)
                             if getattr(b, "subagent_role", "") or (getattr(b, "tool_name", "") or "").lower() in ("subagent", "task")), None)
                opener = getattr(self.app, "_open_subagent_chat", None)
                if cand is not None and callable(opener):
                    opener(cand)
                else:
                    self.app.notify("Subagent is starting — please wait a moment.", title="Subagent", timeout=2.0)
            except Exception:
                pass
            return
        self._user_toggled = True
        self.is_expanded = not self.is_expanded
        self.details_widget.styles.display = "block" if self.is_expanded else "none"
        self._update_display(update_details=True)
        app = getattr(self, "app", None)
        if self.is_expanded and app and hasattr(app, "_scroll_chat_to_end_if_enabled"):
            app._scroll_chat_to_end_if_enabled()
        now = time.time()
        if now - float(getattr(self, "_last_tok_bar_ts", 0.0) or 0.0) >= 0.2:
            self._last_tok_bar_ts = now
            if app and hasattr(app, "_update_bottom_token_bar"):
                app._update_bottom_token_bar()

    def clear(self) -> None:
        if self._typewriter_timer is not None:
            try:
                self._typewriter_timer.stop()
            except Exception:
                pass
            self._typewriter_timer = None
        self.tool_name = ""
        self.target = ""
        self.live_text = ""
        self._target_code = ""
        self._displayed_code = ""
        self.is_expanded = False
        self._user_toggled = False
        self.start_time = None
        try:
            self.styles.display = "none"
            self.header_widget.update("")
            self.details_widget.update("")
            self.details_widget.styles.display = "none"
        except Exception:
            pass
