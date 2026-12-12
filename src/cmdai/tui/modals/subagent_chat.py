import time
from typing import Dict, Any, List, Optional
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Static

from ...agent.render import split_thinking_text, strip_internal_markup
from ..widgets import AssistantTurnCard

# The model-name spinner, so the task label animates the same way rather than
# inventing a second set of glyphs. It lives in app.py, which cannot be
# imported from here without a cycle, so the two values are repeated - and the
# test below fails if app.py's ever change.
META_MARKERS = ["⌬", "✻"]


def _clean_for_compare(text: str) -> str:
    """Normalise prose before deciding "is this the same block?".

    The report comes raw (tool tags, ``</think:ID>`` markers, stray blank
    lines) while the streamed prose is already filtered. Comparing them
    verbatim always said "different", so the closing report was appended a
    second time. Strip the protocol and collapse whitespace on both sides.
    """
    try:
        clean = strip_internal_markup(str(text or ""), keep_thinking=False)
    except Exception:
        clean = str(text or "")
    return " ".join(clean.split())

SUBAGENT_CHAT_CSS = """
SubagentChatModal {
    width: 100%;
    height: 100%;
    min-width: 100%;
    min-height: 100%;
    align: left top;
    background: #000000;
    color: #c9d1d9;
    padding: 0;
    margin: 0;
    overflow: hidden hidden;
    scrollbar-size-vertical: 0;
    scrollbar-size-horizontal: 0;
    scrollbar-gutter: auto;
}

/* Fullscreen, frameless, no margin - mirrors #chat-scroll in styles.py so the
   window reads as the normal chat. */
#subagent-modal-dialog {
    width: 100%;
    height: 100%;
    max-width: 100%;
    max-height: 100%;
    background: #000000;
    border: none;
    padding: 0;
    margin: 0;
    overflow: hidden hidden;
    scrollbar-size-vertical: 0;
    scrollbar-size-horizontal: 0;
}

#subagent-chat-scroll {
    width: 100%;
    height: 1fr;
    margin: 0;
    padding: 0 0 0 2;
    scrollbar-size-vertical: 0;
    scrollbar-size-horizontal: 0;
    scrollbar-gutter: auto;
}

.subagent-agent-box {
    width: 100%;
    height: auto;
    background: transparent;
    border: none;
    padding: 1 0 1 2;
    margin: 1 0;
    color: #e6edf3;
}

.subagent-card {
    width: 100%;
    height: auto;
    background: transparent;
    border: none;
    margin: 0;
    padding: 0;
}

.subagent-sibling-hint {
    color: #484f58;
}

/* Task dock: sits at the bottom, matches #bottom-dock layout in the chat. */
#subagent-task-dock {
    dock: bottom;
    height: auto;
    width: 100%;
    background: #000000;
    /* The footer above already contributes one line; a top padding here made
       the window show two blank lines under the report. */
    padding: 0 0 0 2;
    margin: 0;
}

/* The "more below" row replaces the existing gap instead of adding one. */
#subagent-task-dock.jump-visible {
    margin-top: -1;
}

/* Task card: looks like #input-card, expanding naturally with task height. */
#subagent-task-card {
    height: auto;
    max-height: 10;
    width: 100%;
    background: #161b22;
    border: none;
    padding: 1 3 1 3;
    margin: 0;
}

#subagent-task-header-row {
    width: 100%;
    height: 1;
    margin: 0 0 1 0;
    padding: 0;
}

#subagent-task-header {
    width: 1fr;
    color: #8b949e;
    text-style: bold;
}

#subagent-task-meta {
    width: auto;
    color: #8b949e;
    text-align: right;
    content-align: right middle;
    padding: 0;
    margin: 0;
}

#subagent-task-body {
    width: 100%;
    height: auto;
    min-height: 1;
    max-height: 8;
    overflow-y: auto;
    scrollbar-size-vertical: 0;
    scrollbar-size-horizontal: 0;
    padding: 0;
    margin: 0;
    color: #e6edf3;
}
"""

class SubagentChatScroll(VerticalScroll):
    """VerticalScroll with the same wheel semantics as the main chat.

    Textual's default wheel scroll would move one line and stop the event, so
    the modal never learned that the user scrolled away from the bottom.  This
    forwards the wheel to the modal's own auto-follow state machine, exactly
    like ``ChatScroll`` does for the lead agent.
    """

    def _host(self) -> Optional["SubagentChatModal"]:
        try:
            screen = self.screen
            return screen if isinstance(screen, SubagentChatModal) else None
        except Exception:
            return None

    def on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        host = self._host()
        if host is None:
            return
        host.scroll_wheel(-3)
        event.prevent_default()
        event.stop()

    def on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        host = self._host()
        if host is None:
            return
        host.scroll_wheel(3)
        event.prevent_default()
        event.stop()


class SubagentChatModal(ModalScreen[None]):
    """Normal-agent-looking read-only chat for one subagent, with left/right
    navigation between sibling subagents and the system prompt dock."""

    CSS = SUBAGENT_CHAT_CSS

    # The App's ctrl+b / scroll actions check this before touching the lead
    # agent's chat, so a subagent view owns those keys while it is open.
    is_subagent_view = True

    BINDINGS = [
        Binding("escape", "dismiss_modal", "Close"),
        Binding("ctrl+q", "dismiss_modal", "Close"),
        Binding("k", "kill_agent", "Stop subagent"),
        Binding("ctrl+b", "send_to_background", "Background", show=False),
        Binding("left", "prev_agent", "Prev", show=False),
        Binding("right", "next_agent", "Next", show=False),
    ]

    @staticmethod
    def _fmt_elapsed(seconds: float) -> str:
        total = max(0, int(seconds or 0))
        if total < 60:
            return f"{total}s"
        minutes, secs = divmod(total, 60)
        if minutes < 60:
            return f"{minutes:02d}:{secs:02d}"
        hours, minutes = divmod(minutes, 60)
        return f"{hours}:{minutes:02d}:{secs:02d}"

    @staticmethod
    def _tool_sig(tool: str, target: str) -> tuple:
        """Signature used to tell "this tool is already on screen" apart."""
        return (str(tool or "").strip().lower(), str(target or "").splitlines()[0].strip().lower())

    @staticmethod
    def _visible_prose(card: Any) -> str:
        """All prose currently on the card, normalised, for report dedupe."""
        parts: List[str] = []
        try:
            for widget in getattr(card, "body_widgets", []) or []:
                raw = getattr(widget, "_raw_markdown", "") or ""
                if raw:
                    parts.append(str(raw))
        except Exception:
            pass
        return _clean_for_compare(" ".join(parts))

    def _agent_running(self, agent: Any = None) -> bool:
        """True while the subagent is still working.

        ``tool_running`` on the marker block is the signal that flips exactly
        when ``finish_subagent`` lands the report, so it owns finalisation.
        Status is only used to keep a restored/queued session alive. A terminal
        status can arrive a moment *before* the result, so we hold the window
        open briefly instead of closing it without the closing report.
        """
        b = self.live_agent if agent is None else agent
        if b is None:
            return False
        status = str(getattr(b, "subagent_status", "") or "").lower()
        if status in ("completed", "failed", "cancelled", "stopped", "finished"):
            if getattr(b, "tool_running", False) and not getattr(b, "result_data", None):
                if self._result_wait_started is None:
                    self._result_wait_started = time.time()
                return (time.time() - self._result_wait_started) < 3.0
            return False
        self._result_wait_started = None
        if bool(getattr(b, "tool_running", False)):
            return True
        if status in ("running", "starting", "working", "pending"):
            return True
        sid = str(getattr(b, "subagent_id", "") or "")
        if sid:
            try:
                from ...agent.tasks import BackgroundTaskManager
                info = BackgroundTaskManager.get_instance().get_subagent(sid)
            except Exception:
                info = None
            if isinstance(info, dict):
                return str(info.get("status", "")).lower() in ("running", "starting", "pending")
        return False

    def _update_task_meta(self, cur: Dict[str, Any], live: bool) -> None:
        """Show the subagent's own clock in the task dock, live or finished."""
        try:
            elapsed_now = float(cur.get("elapsed", 0.0) or 0.0)
            if live and self.live_agent is not None:
                started = getattr(self.live_agent, "start_time", None)
                if started:
                    elapsed_now = max(elapsed_now, time.time() - float(started))
                else:
                    elapsed_now = max(
                        elapsed_now,
                        time.monotonic() - float(getattr(self.live_agent, "subagent_started", time.monotonic())),
                    )
            dur = self._fmt_elapsed(elapsed_now)
            if self.agent_total > 1:
                meta_lbl = f"[dim]Agent {self.agent_index} of {self.agent_total} · {dur} · esc[/dim]"
            else:
                meta_lbl = f"[dim]{dur} · esc[/dim]"
            if meta_lbl != getattr(self, "_meta_shown", ""):
                self._meta_shown = meta_lbl
                self.query_one("#subagent-task-meta", Static).update(meta_lbl)
        except Exception:
            pass

    def __init__(
        self,
        role: str,
        goal: str,
        system_prompt: str,
        history: Optional[List[Dict[str, Any]]] = None,
        findings: Optional[List[str]] = None,
        agent_index: int = 1,
        agent_total: int = 1,
        agents: Optional[List[Dict[str, Any]]] = None,
        live_agent: Optional[Any] = None,
        thinking: str = "",
        name: Optional[str] = None,
        id: Optional[str] = None,
        classes: Optional[str] = None,
        **kwargs
    ):
        kwargs.pop("thinking", None)
        super().__init__(name=name, id=id, classes=classes)
        self.thinking = str(thinking or "")
        self.agents: List[Dict[str, Any]] = list(agents) if agents else [{
            "role": role, "goal": goal, "system_prompt": system_prompt,
            "history": history or [], "findings": findings or [],
            "status": "completed",
            "thinking": thinking,
        }]
        self.agent_index = max(1, min(agent_index, len(self.agents)))
        self.agent_total = len(self.agents)
        self.live_agent = live_agent
        self._refresh_timer = None
        # Incremental state for the live window. The window grows the way the
        # lead agent's card grows: new prose and new tools are appended, never
        # rebuilt. That matters because the old path wiped the card and
        # remounted every block five times a second, so finished tools were
        # destroyed and recreated and the whole window flickered while only one
        # tool was actually running.
        self._live_done = 0        # items already emitted
        self._emitted_keys = set()  # stable signatures for live appends
        self._live_notes_done = 0  # progress notes already emitted
        self._live_todo_open = False   # a <tool:todo> run is still open
        self._live_summary = ""    # closing report already appended
        self._live_footed = False  # card.finish() already called
        self._task_shown = ""      # task text already in the dock
        self._stream_seq = 0
        self._stream_tools: Dict[str, Any] = {}
        # Cached widgets/labels so a 20 Hz refresh does not rebuild identical
        # strings: the elapsed clock only changes once a second anyway.
        self._meta_shown = ""
        self._last_header_time = 0.0
        self._result_wait_started = None
        self._generating_sig = None
        # Which sibling is the live one.  Navigation must still be able to
        # show the finished agents while another one runs.
        self._live_index = (self.agent_index - 1) if live_agent is not None else None
        # Auto-follow state, copied from the lead chat.  A manual scroll locks
        # the view for two seconds so new tokens cannot yank it back.
        self.auto_scroll_enabled = True
        self._last_user_scroll_time = 0.0
        self._last_auto_scroll_time = 0.0
        self._scroll_after_refresh_pending = False
        self._follow_hint_visible = False
        # Per-turn text/thinking accumulation for the live stream.  Text is
        # replaced, not appended, so a half tag never becomes visible prose.
        self._stream_text_buf = ""
        self._stream_prose = ""
        self._stream_body_finalized = True
        # One reasoning phase at a time.  A phase opens on the first reasoning
        # chunk, owns one ThinkingBlock, and is sealed when prose or a tool
        # starts.  The next reasoning chunk opens a NEW block with its own
        # clock, exactly like the lead agent.  The old code kept a single
        # widget for the whole run and kept rewriting its elapsed with the
        # subagent's total runtime, so a finished block showed 13.7s, then
        # 56.8s, while its text never changed.
        self._stream_has_reasoning = False
        self._stored_thinking = ""
        self._think_open = False
        self._think_started_ts = 0.0
        self._think_last_ts = 0.0
        self._think_text = ""
        self._think_widget = None

    def _finish_thinking_blocks(self, card: Any) -> None:
        """Finish every visible thinking block without unmounting it."""
        try:
            from ..widgets.cards import ThinkingBlock
            for tb in card.query(ThinkingBlock):
                if not getattr(tb, "is_finished", True):
                    tb.finish()
        except Exception:
            pass

    def _reset_stream_state(self) -> None:
        self._stream_seq = 0
        self._stream_tools = {}
        self._stream_text_buf = ""
        self._stream_prose = ""
        self._stream_body_finalized = True
        self._stream_has_reasoning = False
        self._stored_thinking = ""
        self._think_reset()

    def _think_reset(self) -> None:
        self._think_open = False
        self._think_started_ts = 0.0
        self._think_last_ts = 0.0
        self._think_text = ""
        self._think_widget = None

    def _reset_stream_text_turn(self, card: Any) -> None:
        """Close the current prose block so text after a tool lands below it."""
        self._stream_text_buf = ""
        self._stream_prose = ""
        self._stream_body_finalized = True
        card.current_body_widget = None
        card.raw_text = ""

    def _set_stream_text(self, card: Any, text: str) -> None:
        text = strip_internal_markup(str(text or ""), keep_thinking=False).strip()
        if not text or text == self._stream_prose:
            return
        self._stream_prose = text
        if self._stream_body_finalized or card.current_body_widget is None:
            card.append_text_block(text)
            self._stream_body_finalized = False
        else:
            card.update_content(text)

    def _move_stream_text_to_thinking(self, card: Any) -> None:
        """The prefix rendered as prose turned out to be reasoning.

        A closing ``</think:ID>`` only arrives at the end of the reasoning, so
        the same characters were already on screen as text.  Hide that block;
        the next ``text_delta`` renders the suffix as a fresh prose block.
        """
        try:
            for widget in list(getattr(card, "body_widgets", []) or [])[-1:]:
                widget.update("")
                widget.styles.display = "none"
        except Exception:
            pass
        card.current_body_widget = None
        card.raw_text = ""
        self._stream_prose = ""
        self._stream_body_finalized = True

    # ------------------------------------------------------------- thinking
    # One block per reasoning phase.  The old code kept a single widget for the
    # whole subagent and kept rewriting its elapsed with the subagent's total
    # runtime, so a block that had already finished kept counting (13.7s, then
    # 56.8s) and later reasoning was merged into that first block.

    def _think_begin(self, card: Any, ts: float) -> Any:
        """Open a reasoning phase and start its clock at the first chunk."""
        # If the answer's prose already started, this reasoning belongs to a
        # later part of the response. Close the current text block first, so
        # the next prose is appended BELOW this Thinking block instead of
        # growing the block above it. Without this the report kept expanding
        # above the new block and the Thinking line appeared to slide down.
        if self._stream_prose.strip() or getattr(card, "current_body_widget", None) is not None:
            self._reset_stream_text_turn(card)
        try:
            tb = card.start_thinking()
        except Exception:
            tb = None
        if tb is None:
            return None
        started = float(ts or 0.0) or time.time()
        self._think_open = True
        self._think_started_ts = started
        self._think_last_ts = started
        self._think_text = ""
        self._think_widget = tb
        tb.thinking_text = ""
        tb.elapsed = 0.0
        tb.start_time = started
        tb.is_finished = False
        try:
            tb.update_header(live=True)
        except Exception:
            pass
        return tb

    def _think_feed(
        self,
        card: Any,
        text: str,
        ts: float = 0.0,
        cumulative: bool = False,
    ) -> None:
        """Add reasoning text to the open phase, opening one when needed.

        ``cumulative`` means ``text`` is the full reasoning so far (the inline
        ``</think:ID>`` path); otherwise it is a delta from the provider's
        dedicated reasoning channel.
        """
        if cumulative:
            text = strip_internal_markup(str(text or ""), keep_thinking=False).strip()
            if not text:
                return
        else:
            # Deltas must not be stripped: a chunk that starts with a space
            # (" thought") carries the word boundary. Stripping every delta
            # glued the words together ("Firstthought").
            text = str(text or "")
            if not text.strip():
                return
        # Something may have closed the widget behind our back (finish_thinking
        # is called by add_tool/append_text_block). Never write into a finished
        # block: that is what kept repainting the first Thinking header.
        if self._think_open and self._think_widget is not None and getattr(
            self._think_widget, "is_finished", False
        ):
            self._think_reset()
        if not self._think_open or self._think_widget is None:
            if self._think_begin(card, ts) is None:
                return
        elif cumulative and text == self._think_text:
            self._think_last_ts = max(self._think_last_ts, float(ts or 0.0))
            return
        if cumulative:
            # Streaming growth of the same phase; never mount a second block.
            if self._think_text and text.startswith(self._think_text):
                self._think_text = text
            elif self._think_text and self._think_text.startswith(text):
                # A shorter view of the same run; keep the longer text.
                pass
            else:
                # The source rewrote this phase (no prefix match). One block
                # per phase, so take the newest full text.
                self._think_text = text
        else:
            self._think_text += text
        self._think_last_ts = max(self._think_last_ts, float(ts or 0.0) or time.time())
        tb = self._think_widget
        if tb is None:
            return
        try:
            tb.thinking_text = self._think_text
            if getattr(tb, "is_expanded", False):
                tb._update_body()
            tb.update_header(live=True)
        except Exception:
            pass

    def _think_seal(self, card: Any = None) -> None:
        """Freeze the open phase at its real reasoning duration.

        The duration is measured between the first and the LAST reasoning
        chunk, not between the first chunk and the tool/text that ended the
        turn: the model can spend a long time generating a tool tag after it
        stopped thinking, and that gap is not thinking time.
        """
        tb = self._think_widget
        if tb is not None:
            elapsed = max(0.0, self._think_last_ts - self._think_started_ts)
            try:
                if not str(getattr(tb, "thinking_text", "") or "").strip():
                    tb.remove()
                else:
                    tb.finish(elapsed if elapsed > 0 else None)
            except Exception:
                pass
        if card is not None:
            try:
                card.thinking_block = None
            except Exception:
                pass
        self._think_reset()

    def _feed_stored_thinking(self, card: Any, text: str, live: bool = True) -> None:
        """Fallback for providers that report reasoning without deltas.

        Some backends expose the whole reasoning only on ``task.thinking``.
        Feed it through the same phase machine, keyed by the last text we saw
        so a stale value after a tool cannot reopen a sealed block.
        """
        text = strip_internal_markup(str(text or ""), keep_thinking=False).strip()
        if not text or text == self._stored_thinking:
            return
        self._stored_thinking = text
        # A whole-reasoning fallback that only becomes available after prose
        # has started is stale: it logically preceded that text. Mounting it
        # now would put a Thinking block under the report (and the report would
        # keep growing above it), which is the "Thinking slides down" bug.
        if not self._think_open and (
            self._stream_prose.strip()
            or getattr(card, "current_body_widget", None) is not None
        ):
            return
        self._think_feed(card, text, time.time(), cumulative=True)
        if not live:
            self._think_seal(card)

    def _emit_replay_thinking(self, card: Any, text: str, elapsed: float = 0.0) -> None:
        """Render one replayed reasoning phase as a finished block."""
        text = strip_internal_markup(str(text or ""), keep_thinking=False).strip()
        if not text:
            return
        try:
            tb = card.start_thinking()
        except Exception:
            tb = None
        if tb is None:
            return
        elapsed = max(0.0, float(elapsed or 0.0))
        tb.thinking_text = text
        tb.start_time = time.time() - elapsed
        tb.elapsed = elapsed
        tb.is_finished = False
        try:
            tb.finish(elapsed if elapsed > 0 else None)
        except Exception:
            pass
        try:
            card.thinking_block = None
        except Exception:
            pass

    @staticmethod
    def _thinking_payload(payload: Any) -> tuple:
        """Unpack a thinking item (plain text or ``{text, elapsed}``)."""
        if isinstance(payload, dict):
            return str(payload.get("text") or ""), float(payload.get("elapsed") or 0.0)
        return str(payload or ""), 0.0

    def _apply_stream_events(self, card: Any, stream: Any, cur: Optional[Dict[str, Any]] = None) -> None:
        """Apply only the new append-only events, in seq order."""
        try:
            events = stream.since(self._stream_seq) if hasattr(stream, "since") else []
        except Exception:
            events = []
        for ev in events:
            try:
                self._stream_seq = int(getattr(ev, "seq", self._stream_seq) or self._stream_seq)
                kind = str(getattr(ev, "kind", "") or "")
                data = getattr(ev, "data", {}) or {}
                ts = float(getattr(ev, "timestamp", 0.0) or 0.0) or time.time()
                if kind == "thinking_delta":
                    chunk = str(data.get("text") or "")
                    if chunk:
                        self._stream_has_reasoning = True
                        self._think_feed(card, chunk, ts, cumulative=False)
                elif kind == "thinking_end":
                    # The provider switched from reasoning to content. Freeze
                    # the block now, at the last reasoning chunk, instead of
                    # waiting for the tool/prose event that comes seconds later.
                    if self._think_open:
                        self._think_last_ts = max(self._think_last_ts, ts)
                        self._think_seal(card)
                elif kind == "text_delta":
                    txt = str(data.get("text") or "")
                    if not txt:
                        continue
                    self._stream_text_buf += txt
                    think, prose = split_thinking_text(self._stream_text_buf)
                    if think:
                        self._stream_has_reasoning = True
                        if self._stream_prose.strip() and prose.strip() != self._stream_prose.strip():
                            self._move_stream_text_to_thinking(card)
                        self._think_feed(card, think, ts, cumulative=True)
                    if prose.strip():
                        # The answer has started: this reasoning phase is over.
                        self._think_seal(card)
                        self._set_stream_text(card, prose)
                elif kind == "tool_start":
                    self._think_seal(card)
                    self._reset_stream_text_turn(card)
                    tid = str(data.get("tool_call_id") or data.get("tool") or "")
                    block = card.add_tool(str(data.get("tool") or "tool"), str(data.get("target") or ""))
                    if block is not None:
                        self._stream_tools[tid] = block
                elif kind == "tool_result":
                    tid = str(data.get("tool_call_id") or data.get("tool") or "")
                    block = self._stream_tools.get(tid)
                    if block is None:
                        # A start could have been missed (stream replaced or the
                        # window opened mid-call). Never leave a spinner behind:
                        # close the newest open block with the same tool name.
                        want = str(data.get("tool") or "").strip().lower()
                        for cand in reversed(list(getattr(card, "tool_blocks", []) or [])):
                            if (
                                getattr(cand, "tool_running", False)
                                and str(getattr(cand, "tool_name", "") or "").strip().lower() == want
                            ):
                                block = cand
                                break
                    if block is not None:
                        res = data.get("result")
                        if not isinstance(res, dict):
                            res = {"success": bool(data.get("ok", True)), "content": str(res or "")}
                        block.finish(res)
                elif kind == "status":
                    st = str(data.get("status") or "")
                    if st:
                        card.current_status = st
                    # The orchestrator reports "thinking / processing…" after a
                    # turn's model call returns. That is a turn boundary even
                    # when the provider never sent a content token, so close
                    # the reasoning phase here as a fallback.
                    if str(data.get("tool") or "").strip().lower() == "thinking":
                        if self._think_open:
                            self._think_seal(card)
            except Exception:
                continue

    def _current_is_live(self) -> bool:
        if self.live_agent is None:
            return False
        return self._live_index is None or (self.agent_index - 1) == self._live_index

    def _current(self) -> Dict[str, Any]:
        if self.live_agent is not None and self._current_is_live():
            b = self.live_agent
            data = {
                "role": getattr(b, "subagent_role", "") or getattr(b, "role", "Subagent"),
                "goal": getattr(b, "subagent_goal", "") or getattr(b, "goal", ""),
                "system_prompt": getattr(b, "subagent_system", "") or getattr(b, "system_prompt", ""),
                "history": list(getattr(b, "subagent_history", []) or getattr(b, "history", []) or []),
                "findings": list(getattr(b, "subagent_findings", []) or getattr(b, "findings", []) or []),
                "notes": list(getattr(b, "subagent_notes", []) or []),
                "events": list(getattr(b, "subagent_events", []) or []),
                "thinking": str(getattr(b, "thinking", "") or getattr(b, "_live_thinking", "") or ""),
                "elapsed": float(getattr(b, "subagent_elapsed", 0.0) or 0.0),
                "thinking_elapsed": float(getattr(b, "subagent_thinking_elapsed", 0.0) or 0.0),
                "stream": getattr(b, "subagent_stream", None),
                "tokens": int(getattr(b, "subagent_tokens", 0) or 0),
                "error": getattr(b, "error_msg", "") if getattr(b, "has_error", False) else "",
                "status": getattr(b, "subagent_status", "") or getattr(b, "status", "running"),
                "summary": str((getattr(b, "result_data", {}) or {}).get("summary", "") or ""),
            }
            started = getattr(b, "subagent_started", None)
            if started:
                import time as _time
                live_elapsed = max(0.0, _time.monotonic() - float(started))
                data["elapsed"] = max(float(data["elapsed"] or 0.0), live_elapsed)
            sid = str(getattr(b, "subagent_id", "") or "")
            if sid:
                try:
                    from ...agent.tasks import BackgroundTaskManager
                    info = BackgroundTaskManager.get_instance().get_subagent(sid)
                except Exception:
                    info = None
                if isinstance(info, dict):
                    if data.get("stream") is None:
                        data["stream"] = info.get("stream")
                    for key in ("events", "notes", "history", "findings"):
                        candidate = list(info.get(key) or [])
                        if len(candidate) > len(data.get(key) or []):
                            data[key] = candidate
                    if not data.get("summary"):
                        data["summary"] = str(info.get("result") or info.get("summary") or "")
                    if not data.get("elapsed"):
                        data["elapsed"] = float(info.get("elapsed") or 0.0)
                    started_wall = float(info.get("start_time") or 0.0)
                    if started_wall > 0:
                        import time as _time
                        wall_elapsed = max(0.0, _time.time() - started_wall)
                        data["elapsed"] = max(float(data.get("elapsed") or 0.0), wall_elapsed)
                    if data.get("status") in ("", "running") and info.get("status"):
                        data["status"] = str(info.get("status"))
            return data
        return self.agents[self.agent_index - 1]

    def compose(self) -> ComposeResult:
        with Vertical(id="subagent-modal-dialog"):
            with SubagentChatScroll(id="subagent-chat-scroll"):
                # Real assistant card: tool blocks, text commentary, thinking, and formatted responses
                yield AssistantTurnCard("Subagent", has_thinking=True, classes="subagent-card", id="subagent-assistant-card")
            # The task dock at the bottom, matching #bottom-dock layout
            with Vertical(id="subagent-task-dock"):
                with Horizontal(id="subagent-jump-bar"):
                    yield Static("", id="subagent-jump-spacer")
                    yield Static("", id="subagent-jump-to-new")
                with Vertical(id="subagent-task-card"):
                    with Horizontal(id="subagent-task-header-row"):
                        yield Static("TASK", id="subagent-task-header")
                        yield Static("[dim]k: Stop  ·  esc: Close[/dim]", id="subagent-task-meta")
                    yield Static("", id="subagent-task-body")

    def on_mount(self) -> None:
        self._spin_idx = 0
        self._spin_timer = self.set_interval(0.18, self._advance_spinner)
        # After the first refresh the card is mounted, so its blocks are appended
        # in call order instead of queueing up unordered.
        self.call_after_refresh(self._render_agent)
        self.call_after_refresh(self._focus_chat)
        if self.live_agent is not None:
            self._refresh_timer = self.set_interval(0.05, self._refresh_live)

    def _focus_chat(self) -> None:
        """Give the chat scroll focus so arrow/Page keys scroll it."""
        try:
            self.query_one("#subagent-chat-scroll", VerticalScroll).focus()
        except Exception:
            pass

    def _advance_spinner(self) -> None:
        """Animate the TASK header label while the shown subagent is working."""
        cur = self._current()
        if not cur:
            return
        running = str(cur.get("status", "")).lower() in ("running", "starting", "working")
        if not running:
            return
        try:
            marker = META_MARKERS[self._spin_idx % len(META_MARKERS)]
            self._spin_idx += 1
            is_bg = bool(getattr(self.live_agent, "is_backgrounded", False))
            if not is_bg:
                try:
                    from ...agent.tasks import BackgroundTaskManager
                    is_bg = BackgroundTaskManager.get_instance().has_active_background()
                except Exception:
                    is_bg = False
            color = "#f59e0b" if is_bg else "#58a6ff"
            self.query_one("#subagent-task-header", Static).update(
                f"[b {color}]{marker}[/][b]  TASK[/]"
            )
        except Exception:
            pass

    # ---------------------------------------------------------------- build

    @staticmethod
    def _stream_items(stream: Any) -> List[Any]:
        """Convert an append-only SubagentStream into chat items.

        Reasoning is cut at every prose/tool boundary so two reasoning runs
        become two ``thinking`` items with their own measured duration.  The
        old version kept one accumulator for the whole run, which merged the
        second run into the first block's text.
        """
        items: List[Any] = []
        thinking = ""
        think_started = 0.0
        think_last = 0.0
        text = ""
        tool_items: Dict[str, Dict[str, Any]] = {}

        def _flush_thinking() -> None:
            nonlocal thinking, think_started, think_last
            if thinking.strip():
                elapsed = max(0.0, think_last - think_started) if think_started else 0.0
                items.append(("thinking", {"text": thinking, "elapsed": elapsed}))
            thinking = ""
            think_started = 0.0
            think_last = 0.0

        try:
            events = list(getattr(stream, "events", []) or [])
        except Exception:
            return items
        for ev in events:
            kind = getattr(ev, "kind", "")
            data = getattr(ev, "data", {}) or {}
            ts = float(getattr(ev, "timestamp", 0.0) or 0.0)
            if kind == "thinking_delta":
                chunk = str(data.get("text") or "")
                if not chunk:
                    continue
                if not think_started:
                    think_started = ts or time.time()
                think_last = ts or think_started
                thinking += chunk
            elif kind == "thinking_end":
                if thinking.strip():
                    think_last = max(think_last, ts)
                    _flush_thinking()
            elif kind == "status":
                # A "thinking / processing…" status closes the turn even when
                # the provider sent no content token between two reasoning
                # runs.
                if str(data.get("tool") or "").strip().lower() == "thinking":
                    _flush_thinking()
            elif kind == "text_delta":
                _flush_thinking()
                chunk = str(data.get("text") or "")
                text += strip_internal_markup(chunk, keep_thinking=True)
                if items and items[-1][0] == "text":
                    items[-1] = ("text", text)
                else:
                    items.append(("text", text))
            elif kind == "tool_start":
                _flush_thinking()
                tid = str(data.get("tool_call_id") or data.get("tool") or "")
                item = {
                    "tool": str(data.get("tool") or ""),
                    "target": str(data.get("target") or ""),
                    "ok": True,
                }
                tool_items[tid] = item
                items.append(("tool", item))
                # A new tool ends the current prose run.
                text = ""
            elif kind == "tool_result":
                tid = str(data.get("tool_call_id") or data.get("tool") or "")
                item = tool_items.get(tid)
                if item is not None:
                    res = data.get("result")
                    item["result"] = res if isinstance(res, dict) else {"content": str(res or "")}
                    item["ok"] = bool(data.get("ok", True))
        _flush_thinking()
        return items

    @staticmethod
    def _items(cur: Dict[str, Any]) -> List[Any]:
        """Flatten a subagent session into chronological order: prose commentary and
        tools interleaved, preserving ALL tools and ALL text generated by the subagent.
        """
        from ...agent.runner import _parse_only

        stream = cur.get("stream")
        if stream is not None and getattr(stream, "events", None):
            stream_items = SubagentChatModal._stream_items(stream)
            if stream_items:
                return stream_items

        raw_events = list(cur.get("events") or [])
        events: List[Dict[str, Any]] = []
        has_typed_events = False
        for ev in raw_events:
            if not isinstance(ev, dict):
                continue
            if "sub_event" in ev:
                sev = ev.get("sub_event")
                if sev in ("tool_called", "tool_done"):
                    t_n = str(ev.get("tool") or "").strip()
                    t_t = str(ev.get("target") or "").strip()
                    t_o = ev.get("output", "")
                    events.append({
                        "tool": t_n,
                        "target": t_t,
                        "result": {"success": bool(ev.get("ok", True)), "content": t_o},
                        "ok": bool(ev.get("ok", True)),
                    })
                elif sev == "text_delta":
                    t_txt = str(ev.get("text") or "").strip()
                    if t_txt and not t_txt.startswith("{"):
                        has_typed_events = True
                        events.append({"type": "text", "content": t_txt})
                continue
            if ev.get("type") == "text":
                t_txt = str(ev.get("content", "") or "").strip()
                if t_txt and not t_txt.startswith("{") and not t_txt.startswith("sub_event"):
                    has_typed_events = True
                    events.append(ev)
                continue
            if ev.get("type") == "thinking":
                t_think = str(ev.get("content", "") or "").strip()
                if t_think:
                    has_typed_events = True
                    events.append(ev)
                continue
            t_name = str(ev.get("tool", "") or ev.get("name") or "").strip().lower()
            if not t_name or t_name in ("subagent", "spawn_subagent"):
                continue
            t_tgt = str(ev.get("target", "") or "").splitlines()[0].strip() if ev.get("target") else ""
            if t_name == "tool" and not t_tgt:
                continue
            events.append(ev)

        # If events contain interleaved typed events (from _sub_model_call / server-side stream),
        # respect that exact chronological order!
        if has_typed_events:
            items: List[Any] = []
            for ev in events:
                if ev.get("type") == "text":
                    t_str = str(ev.get("content", "") or "").strip()
                    if t_str:
                        items.append(("text", t_str))
                elif ev.get("type") == "thinking":
                    t_think = str(ev.get("content", "") or "").strip()
                    if t_think:
                        items.append(("thinking", t_think))
                else:
                    items.append(("tool", ev))
            return items

        items: List[Any] = []
        history = cur.get("history") or []
        cursor = 0
        for i, msg in enumerate(history):
            if msg.get("role") != "assistant":
                continue
            content = str(msg.get("content", "") or "")
            parsed_segs = _parse_only(content)
            has_tool = any(kind == "tool" for kind, _ in parsed_segs)
            for kind, payload in parsed_segs:
                if kind == "text":
                    txt = str(payload or "").strip()
                    if txt:
                        items.append(("text", txt))
                    continue
                if kind == "tool":
                    if cursor < len(events):
                        items.append(("tool", events[cursor]))
                        cursor += 1
                    else:
                        t_name, t_attrs = payload if isinstance(payload, tuple) else (str(payload), {})
                        arg_sum = str(t_attrs.get("path") or t_attrs.get("query") or t_attrs.get("cmd") or t_attrs.get("pattern") or t_attrs.get("text") or t_attrs.get("note") or "")[:80]
                        items.append(("tool", {
                            "tool": t_name,
                            "target": arg_sum,
                            "args": dict(t_attrs or {}),
                            "ok": True,
                        }))

            if not has_tool and cursor < len(events):
                if i + 1 < len(history) and history[i + 1].get("role") == "user":
                    user_msg = str(history[i + 1].get("content", "") or "")
                    if "[tool:" in user_msg:
                        count_in_user = user_msg.count("[tool:")
                        for _ in range(count_in_user):
                            if cursor < len(events):
                                items.append(("tool", events[cursor]))
                                cursor += 1

        # Append any remaining executed tools that were run without XML tags
        for ev in events[cursor:]:
            items.append(("tool", ev))
        return items

    def _emit_items(
        self,
        card: Any,
        items: List[Any],
        start: int,
        include_thinking: bool = True,
    ) -> None:
        """Append items[start:] to the card, mounting text blocks and tool blocks.

        ``include_thinking`` is False for the live path, where the phase
        machine already owns the reasoning blocks; replay turns it on.
        """
        for kind, payload in items[start:]:
            if kind == "thinking":
                if not include_thinking:
                    continue
                think_text, think_el = self._thinking_payload(payload)
                if think_text.strip():
                    self._emit_replay_thinking(card, think_text, think_el)
                continue
            if kind == "text":
                txt_clean = str(payload or "").strip()
                if not txt_clean:
                    continue
                self._think_seal(card)
                think, prose = split_thinking_text(txt_clean)
                if include_thinking and think.strip():
                    self._emit_replay_thinking(card, think, 0.0)
                prose = strip_internal_markup(prose, keep_thinking=False).strip()
                if prose:
                    card.append_text_block(prose)
                continue
            ev = payload
            tool = str(ev.get("tool", "") or ev.get("name") or "").strip()
            raw_tgt = str(ev.get("target", "") or "")
            first_tgt = raw_tgt.splitlines()[0].strip() if raw_tgt else ""
            if not tool or (tool.lower() == "tool" and not first_tgt):
                continue
            if tool in ("subagent", "spawn_subagent"):
                continue

            self._think_seal(card)
            res = ev.get("result")
            if not isinstance(res, dict):
                res = {"success": bool(ev.get("ok", True)), "content": str(res or "")}
            else:
                res = dict(res)
            if "\n" in raw_tgt and not res.get("content"):
                res["content"] = raw_tgt.split("\n", 1)[1].lstrip("\r\n")

            block = card.add_tool(tool, first_tgt)
            if block is not None:
                self._last_emitted_tool_sig = self._tool_sig(tool, first_tgt)
                block.finish(res)

    def _build_card(self, cur: Dict[str, Any], live: bool = False) -> Any:
        """Replay a finished subagent session into a real AssistantTurnCard.

        Used for a finished subagent and whenever the shown subagent changes.
        A running one goes through _advance_live instead, which appends rather
        than rebuilding.
        """
        card = self.query_one("#subagent-assistant-card", AssistantTurnCard)
        card.model_name = str(cur.get("role", "Subagent"))
        card.has_error = False
        # Wipe whatever the previously shown subagent left behind.
        for container in (card.flow_container, card.thinking_container, card.loading_container):
            try:
                container.remove_children()
            except Exception:
                pass
        for attr in ("tool_blocks", "body_widgets"):
            if hasattr(card, attr):
                try:
                    setattr(card, attr, [])
                except Exception:
                    pass
        card.current_body_widget = None
        card.raw_text = ""
        card.thinking_block = None
        card.loading_block = None
        card._last_finalized_text = ""
        card.tool_blocks = []
        card.body_widgets = []
        try:
            card.footer_widget.update("")
        except Exception:
            pass
        try:
            card.clear_generating_tool()
        except Exception:
            pass
        try:
            card.is_generating = bool(live)
        except Exception:
            pass
        if live and getattr(card, "_spinner_timer", None) is None:
            try:
                card._start_spinner()
            except Exception:
                pass
        try:
            card.update_header()
        except Exception:
            pass

        # Reset the incremental state for both replay paths.  Without this,
        # switching from a finished agent back to the live one kept
        # _live_footed=True and the live card never received its "Done" footer.
        self._live_done = 0
        self._live_notes_done = 0
        self._live_todo_open = False
        self._live_summary = ""
        self._live_footed = False
        self._emitted_keys = set()
        self._last_emitted_tool_sig = None
        self._generating_sig = None
        self._think_reset()
        self._stored_thinking = ""
        self._stream_has_reasoning = False

        stream = cur.get("stream")
        if stream is not None and getattr(stream, "events", None):
            self._reset_stream_state()
            self._apply_stream_events(card, stream, cur)
            # Some providers expose reasoning only on the task rather than as
            # events. Feed it once through the phase machine; when the stream
            # did carry reasoning, this must not run or it would mount a
            # duplicate block with the same text.
            think_val = str(cur.get("thinking") or "").strip()
            if think_val and not self._stream_has_reasoning:
                self._feed_stored_thinking(card, think_val, live=live)
            has_text = any(getattr(ev, "kind", "") == "text_delta" for ev in stream.events)
            summary = str(cur.get("summary", "") or "").strip()
            if summary and not has_text and _clean_for_compare(summary) != _clean_for_compare(self._stream_prose):
                self._think_seal(card)
                card.append_text_block(summary)
            status = str(cur.get("status", "completed") or "completed").lower()
            failed = status == "failed" or bool(cur.get("error"))
            card.has_error = bool(failed)
            if failed:
                card.append_error_block(str(cur.get("error") or summary or "Subagent failed."))
            if not live:
                self._think_seal(card)
                self._finish_thinking_blocks(card)
                elapsed = float(cur.get("elapsed", 0.0) or 0.0)
                tokens = int(cur.get("tokens", 0) or 0)
                card.finish(
                    elapsed=elapsed if elapsed >= 0.05 else None,
                    tokens=tokens,
                    tok_s=(tokens / elapsed) if (tokens and elapsed >= 0.05) else 0.0,
                )
            self._update_task_meta(cur, live)
            try:
                self.query_one("#subagent-task-body", Static).update(self._task_text(cur))
            except Exception:
                pass
            return card

        # No stream: replay history/events. Thinking items are rendered from
        # the item list itself, one block per reasoning run.
        think_val = str(cur.get("thinking") or getattr(self.live_agent, "thinking", "") or "").strip()
        items = self._items(cur)
        has_think_items = any(
            k == "thinking"
            or (k == "text" and bool(split_thinking_text(str(p or ""))[0].strip()))
            for k, p in items
        )
        if think_val and not has_think_items:
            self._feed_stored_thinking(card, think_val, live=live)
        if not live:
            self._think_seal(card)
            self._finish_thinking_blocks(card)

        # The full replay uses the same item list the live path appends from,
        # so a finished subagent and a running one read identically.
        self._live_done = 0
        self._live_notes_done = 0
        self._live_todo_open = False
        self._live_summary = ""
        self._live_footed = False
        self._emitted_keys = set()
        self._last_emitted_tool_sig = None
        self._generating_sig = None
        self._emit_items(card, items, 0)
        # Remember the last replayed reasoning phase so the next live tick
        # does not mount it a second time from cur["thinking"].
        for k, p in items:
            if k == "thinking":
                self._stored_thinking = self._thinking_payload(p)[0].strip()
            elif k == "text":
                inline_think, _ = split_thinking_text(str(p or ""))
                if inline_think.strip():
                    self._stored_thinking = inline_think.strip()
        counts: Dict[str, int] = {}
        for item in items:
            self._emitted_keys.add(self._item_key(item, counts))
        self._live_done = len(items)

        # Progress notes: only append note if it wasn't already emitted as an agent_note tool
        emitted_notes = set()
        for k, p in items:
            if k == "tool" and isinstance(p, dict):
                t_name = str(p.get("tool", "")).lower()
                if t_name == "agent_note":
                    note_val = str((p.get("args") or {}).get("text") or p.get("target") or "").strip()
                    if note_val:
                        emitted_notes.add(note_val)

        notes = [str(n or "").strip() for n in (cur.get("notes") or [])]
        notes = [n for n in notes if n and n not in emitted_notes]
        tool_kw = ("read", "edit", "write", "glob", "search", "shell", "command", "terminal", "bash", "ls", "scratch", "todo")
        if notes:
            self._think_seal(card)
        for note in notes:
            words = note.split(None, 1)
            t_cand = words[0].lower() if words else ""
            if t_cand in tool_kw:
                if t_cand in ("shell", "terminal", "bash"):
                    t_cand = "command"
                t_arg = words[1].strip() if len(words) > 1 else ""
                tb = card.add_tool(t_cand, t_arg)
                if tb is not None:
                    tb.finish({"result": "completed"})
            else:
                card.append_text_block(note)
        self._live_notes_done = len(notes)

        # The report the lead agent reads, as plain closing text.
        summary = str(cur.get("summary", "")).strip()
        if summary and _clean_for_compare(summary) not in self._visible_prose(card):
            card.append_text_block(summary)

        status = str(cur.get("status", "completed")).lower()
        elapsed = float(cur.get("elapsed", 0.0) or 0.0)
        tokens = int(cur.get("tokens", 0) or 0)
        failed = status == "failed" or bool(cur.get("error"))
        card.has_error = bool(failed)
        if failed:
            card.append_error_block(str(cur.get("error") or summary or "Subagent failed."))
            try:
                card.update_header()
            except Exception:
                pass
        if live:
            # Still working: keep the card generating so the footer reads
            # "Running" with the tool it is on, exactly like the lead agent.
            tool_and_target = str(getattr(self.live_agent, "subagent_live_tool", "") or "").strip()
            if tool_and_target and tool_and_target.lower() not in ("starting", "working", "thinking", "processing…", "processing..."):
                tool = tool_and_target.split(" ", 1)[0]
                if tool.lower() in ("shell", "terminal", "bash", "sh", "cmd", "run_command", "exec"):
                    tool = "command"
                target = tool_and_target.split(" ", 1)[1] if " " in tool_and_target else ""
                first_tgt = target.splitlines()[0].strip() if target else ""
                if tool.lower() in ("thinking", "processing") or getattr(self, "_last_emitted_tool_sig", None) == self._tool_sig(tool, first_tgt):
                    card.clear_generating_tool()
                    self._generating_sig = None
                else:
                    sig = self._tool_sig(tool, first_tgt)
                    if getattr(self, "_generating_sig", None) != sig:
                        self._generating_sig = sig
                        # A running tool ends the reasoning phase; freeze its
                        # clock before the card clears the block itself.
                        self._think_seal(card)
                        card.set_generating_tool(tool, target)
            else:
                card.clear_generating_tool()
                self._generating_sig = None
        else:
            card.finish(
                elapsed=elapsed if elapsed >= 0.05 else None,
                tokens=tokens,
                tok_s=(tokens / elapsed) if (tokens and elapsed >= 0.05) else 0.0,
            )
        self._update_task_meta(cur, live)
        try:
            self.query_one("#subagent-task-body", Static).update(self._task_text(cur))
        except Exception:
            pass
        return card

    def _render_agent(self) -> None:
        live = self._current_is_live() and self._agent_running()
        try:
            self._build_card(self._current(), live=live)
        except Exception:
            pass

        def _after() -> None:
            self._scroll_chat_to_end_if_enabled(force=True)
        try:
            self.call_after_refresh(_after)
        except Exception:
            pass

    def _task_text(self, cur: Dict[str, Any]) -> str:
        """The task shown in the dock, with a fallback when goal is missing."""
        task = str(cur.get("goal", "") or "").strip()
        if task.startswith("{") and any(k in task for k in ("sub_event", "goal", "task", "target")):
            try:
                import json as _json
                p = _json.loads(task)
                if isinstance(p, dict):
                    task = str(p.get("goal") or p.get("task") or p.get("target") or "").strip()
            except Exception:
                pass
        if not task:
            for msg in (cur.get("history") or []):
                if isinstance(msg, dict) and msg.get("role") == "user":
                    cand = str(msg.get("content") or "").strip()
                    if cand and not cand.startswith("[tool:"):
                        task = cand[:500]
                        break
        if not task:
            role = str(cur.get("role") or "Subagent").strip()
            task = f"{role} — zadanie nie zostało zapisane w opisie."
        return task

    def _show_task(self, cur: Dict[str, Any]) -> None:
        """The task the lead agent wrote, in the TASK dock."""
        task = self._task_text(cur)
        if task == self._task_shown:
            return
        self._task_shown = task
        try:
            self.query_one("#subagent-task-body", Static).update(task)
        except Exception:
            pass

    def _item_key(self, item: Any, counts: Dict[str, int]) -> str:
        kind = item[0]
        payload = item[1] if len(item) > 1 else ""
        if kind == "tool" and isinstance(payload, dict):
            lines = str(payload.get("target", "")).splitlines()
            first = lines[0] if lines else ""
            base = f"tool|{payload.get('tool', '')}|{first}"
        elif kind == "thinking":
            # Keyed by text only: the measured elapsed grows while the phase
            # streams, and including it would mint a new key on every tick.
            think_text = payload.get("text") if isinstance(payload, dict) else payload
            base = f"thinking|{str(think_text)[:160]}"
        elif kind == "text":
            base = f"text|{str(payload)[:160]}"
        else:
            base = f"{kind}|{payload}"
        n = counts.get(base, 0)
        counts[base] = n + 1
        return f"{base}|{n}"

    def _advance_live(self, cur: Dict[str, Any], running: bool) -> None:
        """Append whatever the subagent produced since the last tick."""
        if not self._current_is_live():
            return
        card = self.query_one("#subagent-assistant-card", AssistantTurnCard)
        card.model_name = str(cur.get("role", "Subagent"))
        self._show_task(cur)
        self._update_task_meta(cur, running)

        stream = cur.get("stream")
        if stream is not None:
            self._apply_stream_events(card, stream, cur)
            if not self._stream_has_reasoning:
                # Provider exposes reasoning only on the task, not as events.
                self._feed_stored_thinking(card, str(cur.get("thinking") or ""), live=running)
            if running:
                now_h = time.time()
                if now_h - self._last_header_time >= 0.2:
                    self._last_header_time = now_h
                    card.update_header()
            elif not self._live_footed:
                self._live_footed = True
                self._think_seal(card)
                self._finish_thinking_blocks(card)
                summary = str(cur.get("summary", "") or "").strip()
                status = str(cur.get("status", "completed") or "completed").lower()
                if status == "failed" or cur.get("error"):
                    card.has_error = True
                    card.append_error_block(str(cur.get("error") or summary or "Subagent failed."))
                elif summary and _clean_for_compare(summary) not in self._visible_prose(card):
                    card.append_text_block(summary)
                elapsed = float(cur.get("elapsed", 0.0) or 0.0)
                tokens = int(cur.get("tokens", 0) or 0)
                card.finish(
                    elapsed=elapsed if elapsed >= 0.05 else None,
                    tokens=tokens,
                    tok_s=(tokens / elapsed) if (tokens and elapsed >= 0.05) else 0.0,
                )
            self._scroll_chat_to_end_if_enabled()
            return

        # No event stream: reasoning comes from the task/history.  The phase
        # machine keeps one live block and closes it when prose or a tool
        # starts; a new reasoning value opens the next block with a new clock.
        live_think = str(getattr(self.live_agent, "thinking", "") or cur.get("thinking") or "").strip()
        if running and live_think:
            self._feed_stored_thinking(card, live_think, live=True)
        elif not running:
            # The final tick can catch a reasoning run that appeared between
            # two polls; render it before closing the card.
            if live_think:
                self._feed_stored_thinking(card, live_think, live=False)
            self._think_seal(card)

        items = self._items(cur)
        counts: Dict[str, int] = {}
        for item in items:
            # Thinking is rendered by the live block above; replaying it here
            # would create a second, reset clock. Skip it before computing a
            # key: its text grows every tick, so keying it would grow the set
            # without ever emitting anything.
            if item[0] == "thinking":
                continue
            key = self._item_key(item, counts)
            if key in self._emitted_keys:
                continue
            self._emitted_keys.add(key)
            self._emit_items(card, [item], 0, include_thinking=False)
        self._live_done = len(items)

        # Update results on any currently running tool blocks as results arrive
        raw_events = list(cur.get("events") or [])
        tool_blocks = list(getattr(card, "tool_blocks", []) or [])
        for i, ev in enumerate(raw_events):
            if i < len(tool_blocks):
                tb = tool_blocks[i]
                if getattr(tb, "tool_running", False):
                    res = ev.get("result")
                    if res is not None:
                        tb.finish(res if isinstance(res, dict) else {"content": str(res)})

        notes = [str(n or "").strip() for n in (cur.get("notes") or [])]
        notes = [n for n in notes if n and not n.startswith("{") and not n.startswith("sub_event")]
        if len(notes) > self._live_notes_done:
            tool_kw = ("read", "edit", "write", "glob", "search", "shell", "command", "terminal", "bash", "ls", "scratch", "todo")
            self._think_seal(card)
            for note in notes[self._live_notes_done:]:
                words = note.split(None, 1)
                t_cand = words[0].lower() if words else ""
                if t_cand in tool_kw:
                    t_arg = words[1].strip() if len(words) > 1 else ""
                    tb = card.add_tool(t_cand, t_arg)
                    if tb is not None:
                        tb.finish({"result": "completed"})
                else:
                    card.append_text_block(note)
            self._live_notes_done = len(notes)

        # The report, once, when there is one. A live run has none until the
        # subagent wraps up.
        summary = str(cur.get("summary", "") or "").strip()
        if summary and _clean_for_compare(summary) not in self._visible_prose(card):
            if _clean_for_compare(summary) != _clean_for_compare(self._live_summary):
                self._live_summary = summary
                self._think_seal(card)
                card.append_text_block(summary)

        if running:
            # One animated line at the bottom, same as the lead agent. The
            # tools above it stay still. No "Thinking" line: between tools the
            # subagent has nothing to show, and an empty pulsing row there read
            # as a tool that did not work.
            tool_and_target = str(getattr(self.live_agent, "subagent_live_tool", "") or "").strip()
            if tool_and_target and tool_and_target.lower() not in ("starting", "working", "thinking", "processing…", "processing..."):
                tool = tool_and_target.split(" ", 1)[0]
                if tool.lower() in ("shell", "terminal", "bash", "sh", "cmd", "run_command", "exec"):
                    tool = "command"
                target = tool_and_target.split(" ", 1)[1] if " " in tool_and_target else ""
                first_tgt = target.splitlines()[0].strip() if target else ""
                # If this tool was already emitted and finished, do not show it as generating!
                last_block = card.tool_blocks[-1] if getattr(card, "tool_blocks", None) else None
                if last_block and not getattr(last_block, "tool_running", False):
                    last_name = (getattr(last_block, "tool_name", "") or "").lower()
                    last_tgt = str(getattr(last_block, "target", "") or "").strip()
                    first_norm = first_tgt.lower().replace("'", '"').strip()
                    last_norm = last_tgt.lower().replace("'", '"').strip()
                    if (last_name in (tool.lower(), "terminal", "shell", "bash", "command")
                            and (not first_tgt or first_norm in last_norm or last_norm in first_norm)):
                        card.clear_generating_tool()
                        return
                if tool.lower() in ("thinking", "processing") or getattr(self, "_last_emitted_tool_sig", None) == self._tool_sig(tool, first_tgt):
                    card.clear_generating_tool()
                    self._generating_sig = None
                else:
                    sig = self._tool_sig(tool, first_tgt)
                    if getattr(self, "_generating_sig", None) != sig:
                        self._generating_sig = sig
                        # A running tool ends the reasoning phase; freeze its
                        # clock before the card clears the block itself.
                        self._think_seal(card)
                        card.set_generating_tool(tool, target)
            else:
                card.clear_generating_tool()
                self._generating_sig = None
            self._scroll_chat_to_end_if_enabled()
            return

        card.clear_generating_tool()
        if not self._live_footed:
            self._live_footed = True
            status = str(cur.get("status", "completed")).lower()
            summary = str(cur.get("summary", "")).strip()
            if status == "failed" or cur.get("error"):
                card.has_error = True
                card.append_error_block(str(cur.get("error") or summary or "Subagent failed."))
            elapsed = float(cur.get("elapsed", 0.0) or 0.0)
            tokens = int(cur.get("tokens", 0) or 0)
            card.finish(
                elapsed=elapsed if elapsed >= 0.05 else None,
                tokens=tokens,
                tok_s=(tokens / elapsed) if (tokens and elapsed >= 0.05) else 0.0,
            )
        self._scroll_chat_to_end_if_enabled()

    # ---------------------------------------------------------------- scroll
    # The same auto-follow state machine as the lead chat (ui_mixin).  Keeping
    # the constants identical matters: a shorter lockout lets the stream yank
    # the view back while the user is reading.

    def _chat_target_y(self, cs: Any) -> float:
        try:
            target = getattr(cs, "scroll_target_y", None)
            if target is not None:
                return float(target)
        except Exception:
            pass
        try:
            return float(cs.scroll_y)
        except Exception:
            return 0.0

    def _chat_is_at_bottom(self, cs: Any, target_y: Optional[float] = None) -> bool:
        try:
            y = float(target_y) if target_y is not None else self._chat_target_y(cs)
            return bool(y >= (float(cs.max_scroll_y) - 2)) or bool(
                getattr(cs, "is_vertical_scroll_end", False)
            )
        except Exception:
            return False

    def _mark_scrolled_up(self) -> None:
        self.auto_scroll_enabled = False
        self._last_user_scroll_time = time.time()

    def _mark_scrolled_down(self, cs: Any, target_y: Optional[float] = None) -> None:
        try:
            if self._chat_is_at_bottom(cs, target_y):
                self.auto_scroll_enabled = True
                self._last_user_scroll_time = 0.0
                self._set_subagent_follow_hint(False)
            else:
                self.auto_scroll_enabled = False
                self._last_user_scroll_time = time.time()
        except Exception:
            pass

    def _refresh_follow_hint(self, cs: Any = None) -> None:
        if cs is None:
            try:
                cs = self.query_one("#subagent-chat-scroll", VerticalScroll)
            except Exception:
                return
        try:
            self._set_subagent_follow_hint(not self._chat_is_at_bottom(cs))
        except Exception:
            pass

    def _scroll_chat_to_end_if_enabled(self, force: bool = False) -> None:
        try:
            cs = self.query_one("#subagent-chat-scroll", VerticalScroll)
            if force:
                self.auto_scroll_enabled = True
                self._last_user_scroll_time = 0.0
                self._last_auto_scroll_time = time.time()
                self._set_subagent_follow_hint(False)
                try:
                    cs.scroll_end(animate=False, immediate=True)
                except TypeError:
                    cs.scroll_end(animate=False)
                return
            if not self.auto_scroll_enabled:
                return
            if getattr(cs, "is_vertical_scrollbar_grabbed", False):
                self.auto_scroll_enabled = False
                return
            if time.time() - self._last_user_scroll_time < 2.0:
                self._set_subagent_follow_hint(True)
                return
            now = time.time()
            if now - self._last_auto_scroll_time < 0.08:
                return
            self._last_auto_scroll_time = now
            self._set_subagent_follow_hint(False)

            def _do_scroll_end() -> None:
                self._scroll_after_refresh_pending = False
                if not self.auto_scroll_enabled:
                    return
                if getattr(cs, "is_vertical_scrollbar_grabbed", False):
                    return
                if time.time() - self._last_user_scroll_time < 2.0:
                    return
                try:
                    cs.scroll_end(animate=False, immediate=True)
                except TypeError:
                    cs.scroll_end(animate=False)

            if not self._scroll_after_refresh_pending:
                self._scroll_after_refresh_pending = True
                self.call_after_refresh(_do_scroll_end)
        except Exception:
            pass

    def scroll_wheel(self, delta: float) -> None:
        try:
            cs = self.query_one("#subagent-chat-scroll", VerticalScroll)
            base = self._chat_target_y(cs)
            target = max(0.0, min(float(cs.max_scroll_y), base + delta))
            try:
                cs.scroll_to(y=target, animate=False, immediate=True)
            except TypeError:
                cs.scroll_relative(y=delta, animate=False)
            if delta < 0:
                self._mark_scrolled_up()
            else:
                self._mark_scrolled_down(cs, target)
            self.call_after_refresh(self._refresh_follow_hint)
        except Exception:
            pass

    def scroll_chat_action(self, action: str) -> None:
        """Entry point for the App's priority scroll/background bindings."""
        try:
            cs = self.query_one("#subagent-chat-scroll", VerticalScroll)
            if action == "up":
                self._mark_scrolled_up()
                cs.scroll_page_up(animate=False)
                self.call_after_refresh(self._refresh_follow_hint)
            elif action == "down":
                cs.scroll_page_down(animate=False)
                self.call_after_refresh(self._mark_scrolled_down, cs)
                self.call_after_refresh(self._refresh_follow_hint, cs)
            elif action == "home":
                self._mark_scrolled_up()
                cs.scroll_home(animate=False)
                self.call_after_refresh(self._refresh_follow_hint)
            elif action == "end":
                try:
                    cs.scroll_end(animate=False, immediate=True)
                except TypeError:
                    cs.scroll_end(animate=False)
                self.auto_scroll_enabled = True
                self._last_user_scroll_time = 0.0
                self._set_subagent_follow_hint(False)
            elif action == "line_up":
                self.scroll_wheel(-2)
            elif action == "line_down":
                self.scroll_wheel(2)
            elif action == "background":
                self.action_send_to_background()
        except Exception:
            pass

    def on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        # Wheel over the task dock still belongs to this chat.
        if getattr(event, "widget", None) is not None and self._event_is_chat_widget(event):
            return
        self.scroll_wheel(-3)
        event.prevent_default()
        event.stop()

    def on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        if getattr(event, "widget", None) is not None and self._event_is_chat_widget(event):
            return
        self.scroll_wheel(3)
        event.prevent_default()
        event.stop()

    def _event_is_chat_widget(self, event: events.MouseScrollUp) -> bool:
        try:
            node = getattr(event, "widget", None)
            while node is not None:
                if node is self.query_one("#subagent-chat-scroll", VerticalScroll):
                    return True
                node = getattr(node, "parent", None)
        except Exception:
            return False
        return False

    def _refresh_live(self) -> None:
        """While the subagent runs, mirror its progress into a real card."""
        b = self.live_agent
        if b is None:
            return
        running = self._agent_running(b)
        if not running and self._refresh_timer:
            # It just finished: one last pass, then stop polling.
            self._refresh_timer.stop()
            self._refresh_timer = None
        try:
            self._advance_live(self._current(), running)
        except Exception:
            pass

    def action_prev_agent(self) -> None:
        if len(self.agents) > 1:
            self.agent_index = (self.agent_index - 2) % len(self.agents) + 1
            self._render_agent()

    def action_next_agent(self) -> None:
        if len(self.agents) > 1:
            self.agent_index = self.agent_index % len(self.agents) + 1
            self._render_agent()

    def action_kill_agent(self) -> None:
        sid = ""
        if self.live_agent is not None and self._current_is_live():
            sid = str(getattr(self.live_agent, "subagent_id", "") or "")
        if not sid:
            cur = self._current()
            sid = str(cur.get("subagent_id", "") or "")
        if sid:
            from ...agent.tasks import BackgroundTaskManager
            BackgroundTaskManager.get_instance().cancel_subagent(sid)
            if self.live_agent is not None:
                self.live_agent.tool_running = False
                self.live_agent._stop_spinner()
                self.live_agent.subagent_status = "cancelled"
                self.live_agent.subagent_live_tool = "Cancelled"
                self.live_agent.update_header()
            if hasattr(self.app, "notify"):
                self.app.notify("Subagent stopped.", timeout=2.0)
            self._refresh_live()

    def action_send_to_background(self) -> None:
        if not self._current_is_live():
            return
        if self.live_agent is not None:
            try:
                self.live_agent.is_backgrounded = True
                self.live_agent.mark_backgrounded()
                sid = str(getattr(self.live_agent, "subagent_id", "") or "")
                if sid:
                    from ...agent.tasks import BackgroundTaskManager
                    BackgroundTaskManager.get_instance().mark_subagent_background(sid)
            except Exception:
                pass
        try:
            if getattr(self.app, "agent_runner", None) is not None:
                self.app.agent_runner.request_background()
        except Exception:
            pass
        if hasattr(self.app, "notify"):
            try:
                self.app.notify(
                    "Subagent moved to background.\nType /bg to open task manager.",
                    title="Background Task",
                    severity="information",
                    timeout=3.5,
                )
            except Exception:
                pass
        self._advance_spinner()
        self.dismiss(None)

    def _is_scroll_at_bottom(self) -> bool:
        try:
            cs = self.query_one("#subagent-chat-scroll", VerticalScroll)
            return self._chat_is_at_bottom(cs)
        except Exception:
            return True

    def _set_subagent_follow_hint(self, visible: bool) -> None:
        if visible == self._follow_hint_visible:
            return
        self._follow_hint_visible = visible
        try:
            bar = self.query_one("#subagent-jump-bar")
            bar.styles.display = "block" if visible else "none"
            self.query_one("#subagent-jump-to-new", Static).update(
                "[b #58a6ff]more below[/] [b #58a6ff]↓[/]" if visible else ""
            )
            # Keep the hint inside the single gap above the task dock.
            self.query_one("#subagent-task-dock").set_class(visible, "jump-visible")
        except Exception:
            pass

    @on(events.Click, "#subagent-jump-to-new")
    def on_subagent_jump_click(self) -> None:
        try:
            cs = self.query_one("#subagent-chat-scroll", VerticalScroll)
            try:
                cs.scroll_end(animate=False, immediate=True)
            except TypeError:
                cs.scroll_end(animate=False)
            self.auto_scroll_enabled = True
            self._last_user_scroll_time = 0.0
            self._set_subagent_follow_hint(False)
        except Exception:
            pass

    @on(events.MouseScrollUp, "#subagent-chat-scroll")
    def on_subagent_scroll_up(self) -> None:
        self.call_after_refresh(lambda: self._set_subagent_follow_hint(not self._is_scroll_at_bottom()))

    @on(events.MouseScrollDown, "#subagent-chat-scroll")
    def on_subagent_scroll_down(self) -> None:
        self.call_after_refresh(lambda: self._set_subagent_follow_hint(not self._is_scroll_at_bottom()))

    def on_key(self, event: events.Key) -> None:
        if event.key in ("up", "down", "pageup", "pagedown", "home", "end"):
            self.call_after_refresh(lambda: self._set_subagent_follow_hint(not self._is_scroll_at_bottom()))

    def action_dismiss_modal(self) -> None:
        if self._refresh_timer:
            self._refresh_timer.stop()
            self._refresh_timer = None
        self.dismiss()
