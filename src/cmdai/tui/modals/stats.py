from typing import Any, Dict
from rich.markup import escape
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Static


def _fmt_tok(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


class StatsModal(ModalScreen[None]):
    """Modal showing session usage, context window bar, and speed metrics."""

    BINDINGS = [
        Binding("escape", "close", "Close"),
        Binding("enter", "close", "Close"),
        Binding("u", "open_usage", "Global Usage"),
    ]

    def __init__(self, stats_data: Dict[str, Any], **kwargs):
        super().__init__(**kwargs)
        self.stats = stats_data

    def compose(self) -> ComposeResult:
        tokens_in = int(self.stats.get("tokens_in", 0) or 0)
        tokens_out = int(self.stats.get("tokens_out", 0) or 0)
        total_tokens = int(self.stats.get("total_tokens") or (tokens_in + tokens_out))
        tools_run = int(self.stats.get("tools_run", 0) or 0)
        tok_s = float(self.stats.get("tok_per_sec", 0.0) or 0.0)
        model_label = str(self.stats.get("model_name") or self.stats.get("model_id") or "—")
        msg_count = int(self.stats.get("message_count", 0) or 0)
        ctx_used = int(self.stats.get("context_tokens", 0) or 0)
        ctx_max = max(1, int(self.stats.get("max_context", 8192) or 8192))
        pct = min(100, int(round((ctx_used / ctx_max) * 100)))
        bar_w = 24
        filled = int(round((pct / 100.0) * bar_w))
        bar_color = "#f85149" if pct >= 85 else ("#d29922" if pct >= 60 else "#58a6ff")
        bar = f"[{bar_color}]{'█' * filled}[/][#21262d]{'░' * max(0, bar_w - filled)}[/]"

        with Vertical(id="modal-dialog"):
            with Horizontal(id="modal-header"):
                yield Static("Session Statistics", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")

            yield Static(
                f"[#8b949e]{'Active Model':<18}[/]  [bold #e6edf3]{escape(model_label)}[/]\n"
                f"[#8b949e]{'Context Window':<18}[/]  {bar}  [bold {bar_color}]{pct}%[/] [dim]({_fmt_tok(ctx_used)} / {_fmt_tok(ctx_max)} tok)[/]\n"
                f"[#8b949e]{'Messages':<18}[/]  [#e6edf3]{msg_count}[/]\n"
                f"[#8b949e]{'Total Tokens':<18}[/]  [bold #58a6ff]{total_tokens:,}[/]  [dim]([/][#79c0ff]{tokens_in:,} in[/] [dim]·[/] [#7ee787]{tokens_out:,} out[/][dim])[/]\n"
                f"[#8b949e]{'Generation Speed':<18}[/]  [#58a6ff]{tok_s:.1f} tok/s[/]\n"
                f"[#8b949e]{'Tool Calls':<18}[/]  [#e6edf3]{tools_run}[/]"
            )
            with Horizontal(id="modal-footer"):
                yield Static("[#8b949e]U[/] [#6e7681]Global Usage (/usage)[/]")

    def action_open_usage(self) -> None:
        app_ref = self.app
        self.dismiss(None)
        if hasattr(app_ref, "_cmd_usage"):
            app_ref.call_later(app_ref._cmd_usage)

    def action_close(self) -> None:
        self.dismiss(None)
