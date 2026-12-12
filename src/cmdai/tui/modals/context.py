import os
import pathlib
from typing import Any, Dict, List, Optional, Set
from rich.style import Style
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import DirectoryTree, Static
from textual.widgets.tree import TreeNode

from ...core.capabilities import (
    cycle_order,
    get_model_capability,
    budget_for,
    normalize_level,
)
from ...core.file_kinds import color_for
from ...core.settings import get_settings


class ContextDirectoryTree(DirectoryTree):

    # Textual's DirectoryTree ships emoji icons (U+1F4C1 / U+1F4C2 / U+1F4C4),
    # which most terminal fonts render as boxes or ticks. Plain geometric
    # glyphs keep the tree readable everywhere.
    ICON_NODE = "▸ "
    ICON_NODE_EXPANDED = "▾ "
    ICON_FILE = "· "

    BINDINGS = [
        Binding("space", "toggle_pin", "Toggle Pin", priority=True),
    ]

    def __init__(self, path: pathlib.Path, pinned: Optional[Set[str]] = None, **kwargs):
        super().__init__(path, **kwargs)
        self.pinned: Set[str] = set(pinned or [])
        self.workdir_path = path.resolve()

    def filter_paths(self, paths: list[pathlib.Path]) -> list[pathlib.Path]:
        ignore_dirs = {
            ".git", ".venv", "venv", "__pycache__", "node_modules",
            ".idea", ".vscode", "dist", "build", ".pytest_cache", ".ruff_cache"
        }
        ignore_exts = {".pyc", ".gguf", ".bin", ".lock", ".sqlite", ".db", ".exe", ".dll"}
        result = []
        for p in paths:
            if p.name in ignore_dirs:
                continue
            if p.name.startswith(".") and not p.is_dir():
                continue
            if p.suffix.lower() in ignore_exts:
                continue
            result.append(p)
        return sorted(result, key=lambda p: (not p.is_dir(), p.name.lower()))

    def render_label(self, node: TreeNode, base_style: Style, style: Style) -> Text:
        text = super().render_label(node, base_style, style)
        # Folder / file names get the same per-type colors as the file picker.
        try:
            path = getattr(getattr(node.data, "path", None), "name", None)
            if path:
                if node.data.path.is_dir():
                    text.stylize(Style(color="#58a6ff", bold=True))
                else:
                    text.stylize(Style(color=color_for(path)))
        except Exception:
            pass
        if node.data and hasattr(node.data, "path") and node.data.path.is_file():
            try:
                rel = os.path.relpath(str(node.data.path), str(self.workdir_path)).replace("\\", "/")
                if rel in self.pinned:
                    prefix = Text("✓ ", style=Style(color="#3fb950", bold=True))
                    text.stylize(Style(color="#ffffff", bold=True))
                    return Text.assemble(prefix, text)
            except Exception:
                pass
        return text

    def action_toggle_pin(self) -> None:
        if self.cursor_node and self.cursor_node.data and hasattr(self.cursor_node.data, "path"):
            if self.cursor_node.data.path.is_file():
                if hasattr(self.screen, "_toggle_file_pin"):
                    self.screen._toggle_file_pin(self.cursor_node.data.path)


class ContextInspectorModal(ModalScreen[Optional[Dict[str, str]]]):

    BINDINGS = [
        Binding("escape", "dismiss_modal", "Close"),
        Binding("space", "toggle_pin", "Toggle Pin", show=False),
        Binding("c", "compact_now", "Compact"),
        Binding("u", "unpin_all", "Unpin All"),
    ]

    def __init__(
        self,
        model_id: str = "",
        system_prompt: str = "",
        messages: list = None,
        pinned_files: Dict[str, str] = None,
        max_context: int = 8192,
        provider: str = "",
        display_name: str = "",
        workdir: str = ".",
        session_stats: Optional[Dict[str, Any]] = None,
        **kwargs
    ):
        super().__init__(**kwargs)
        self.model_id = model_id
        self.provider = provider
        self.display_name = str(display_name or "").strip()
        self.system_prompt = system_prompt or ""
        self.messages = messages or []
        self.pinned_files = dict(pinned_files or {})
        self.max_context = max_context
        self.workdir = os.path.abspath(workdir)
        self.session_stats = dict(session_stats or {})
        self.settings = get_settings()

    def _estimate_tokens(self, text: str) -> int:
        return max(1, len(text) // 4) if text else 0

    def _compute_breakdown(self) -> Dict[str, Any]:
        sys_tokens = self._estimate_tokens(self.system_prompt)
        pinned_tokens = sum(self._estimate_tokens(content) for content in self.pinned_files.values())
        user_tokens = 0
        assistant_tokens = 0
        tool_tokens = 0
        heaviest: List[tuple] = []

        for path, content in self.pinned_files.items():
            tok = self._estimate_tokens(content)
            if tok > 0:
                heaviest.append((tok, f"Pinned: {path}"))

        for idx, m in enumerate(self.messages):
            role = str(m.get("role", "") or "").lower()
            raw = str(m.get("content", "") or "")
            tok = self._estimate_tokens(raw)
            think_raw = str(m.get("thinking", "") or m.get("reasoning_content", "") or "")
            think_tok = self._estimate_tokens(think_raw)
            tc_tok = 0
            tcs = m.get("tool_calls")
            if isinstance(tcs, list):
                for tc in tcs:
                    if isinstance(tc, dict):
                        fn = tc.get("function")
                        if isinstance(fn, dict):
                            tc_tok += self._estimate_tokens(
                                str(fn.get("name", "") or "") + str(fn.get("arguments", "") or "")
                            )
                        else:
                            tc_tok += self._estimate_tokens(str(tc))
                    else:
                        tc_tok += self._estimate_tokens(str(tc or ""))
            stripped = raw.lstrip()
            if role == "tool" or stripped.startswith(("[tool:", "<tool_response")):
                tool_tokens += tok + tc_tok
                if tok + tc_tok > 0:
                    first_line = stripped.splitlines()[0][:36] if stripped else f"tool #{idx + 1}"
                    heaviest.append((tok + tc_tok, f"Tool: {first_line}"))
            elif role == "user":
                user_tokens += tok
            else:
                assistant_tokens += tok + think_tok
                if tc_tok > 0:
                    tool_tokens += tc_tok
                    heaviest.append((tc_tok, f"Tool call #{idx + 1}"))

        # Estimate rules & memory in workdir
        rules_tokens = 0
        for rname in ("AGENTS.md", ".cmdaicode/AGENTS.md", ".cmdai/memory.md"):
            rp = os.path.join(self.workdir, rname)
            if os.path.isfile(rp):
                try:
                    with open(rp, "r", encoding="utf-8", errors="replace") as f:
                        rules_tokens += self._estimate_tokens(f.read(64_000))
                except Exception:
                    pass

        # Estimate MCP & tool schemas if app has mcp_client
        mcp_tokens = 0
        mcp_tool_count = 0
        try:
            app = getattr(self, "app", None)
            client = getattr(app, "mcp_client", None) if app else None
            if client and hasattr(client, "tool_definitions"):
                defs = client.tool_definitions() or []
                mcp_tool_count = len(defs)
                mcp_tokens = sum(self._estimate_tokens(str(d)) for d in defs)
        except Exception:
            pass

        msg_tokens = user_tokens + assistant_tokens + tool_tokens
        total_used = sys_tokens + pinned_tokens + msg_tokens + mcp_tokens + rules_tokens
        sess_cfg = self.settings.config.get("session", {}) if isinstance(self.settings.config.get("session"), dict) else {}
        threshold_pct = max(50, min(99, int(sess_cfg.get("auto_compact_threshold", 97) or 97)))
        compact_at_tokens = int((self.max_context * threshold_pct) / 100)
        left_before_compact = max(0, compact_at_tokens - total_used)

        heaviest.sort(key=lambda x: x[0], reverse=True)
        return {
            "sys_tokens": sys_tokens,
            "pinned_tokens": pinned_tokens,
            "user_tokens": user_tokens,
            "assistant_tokens": assistant_tokens,
            "tool_tokens": tool_tokens,
            "msg_tokens": msg_tokens,
            "mcp_tokens": mcp_tokens,
            "mcp_tool_count": mcp_tool_count,
            "rules_tokens": rules_tokens,
            "total_used": total_used,
            "threshold_pct": threshold_pct,
            "left_before_compact": left_before_compact,
            "top_heaviest": heaviest[:3],
        }

    def _render_info_content(self) -> str:
        bd = self._compute_breakdown()
        total_used = bd["total_used"]
        pct = min(100, int((total_used / max(1, self.max_context)) * 100))

        bar_len = 26
        fill_len = int(bar_len * (pct / 100.0))
        empty_len = bar_len - fill_len
        bar_color = "#f85149" if pct >= bd["threshold_pct"] else ("#d29922" if pct >= int(bd["threshold_pct"] * 0.8) else "#58a6ff")
        bar = f"[{bar_color}]{'█' * fill_len}[/][#30363d]{'░' * empty_len}[/]"

        cap = get_model_capability(self.model_id, provider_id=self.provider)
        gen = self.settings.config.get("generation", {})
        levels = cycle_order(cap.levels) if (cap and cap.thinking) else []
        active_reasoning = normalize_level(gen.get("reasoning_level")) or (
            cap.default_level if cap else ""
        )

        session_tokens = 0
        if self.session_stats:
            session_tokens = int(self.session_stats.get("tokens_in", 0) or 0) + int(self.session_stats.get("tokens_out", 0) or 0)

        model_label = self.display_name or self.model_id
        model_detail = self.provider or "active"
        if self.display_name and self.model_id:
            model_detail = f"{self.model_id} · {model_detail}"
        lines = [
            f"[dim]Model:[/]          [bold white]{model_label}[/] [dim]({model_detail})[/dim]",
            f"[dim]Active Window:[/]  [bold #58a6ff]{total_used:,}[/] [dim]/ {self.max_context:,} tokens ({pct}%)[/dim]",
            f"{bar}",
            f"[dim]Auto-Compact:[/]   [bold white]{bd['threshold_pct']}%[/] [dim]· {bd['left_before_compact']:,} tokens left[/dim]",
            f"[dim]Session Usage:[/]  [bold #bc8cff]{session_tokens:,}[/] [dim]tokens cumulative (API total)[/dim]\n",
            "[bold white]Active Context Breakdown[/]",
            f"  [b #58a6ff]•[/] System Prompt:     {bd['sys_tokens']:>6,} tokens",
            f"  [b #58a6ff]•[/] MCP & Schemas ({bd['mcp_tool_count']}): {bd['mcp_tokens']:>6,} tokens",
            f"  [b #58a6ff]•[/] Rules & Memory:    {bd['rules_tokens']:>6,} tokens",
            f"  [b #58a6ff]•[/] Pinned Files ({len(self.pinned_files)}):  {bd['pinned_tokens']:>6,} tokens",
            f"  [b #58a6ff]•[/] User Messages:     {bd['user_tokens']:>6,} tokens",
            f"  [b #58a6ff]•[/] Assistant Turns:   {bd['assistant_tokens']:>6,} tokens",
            f"  [b #58a6ff]•[/] Tool Outputs:      {bd['tool_tokens']:>6,} tokens",
            f"  [b #58a6ff]•[/] Free Headroom:     {max(0, self.max_context - total_used):>6,} tokens\n",
        ]

        if bd["top_heaviest"]:
            lines.append("[bold white]Top 3 Heaviest[/]")
            for tok, label in bd["top_heaviest"]:
                lines.append(f"  [b #d29922]•[/] {label} [dim]({tok:,}t)[/dim]")
            lines.append("")

        lines.append("[bold white]Thinking & Reasoning[/]")

        if levels:
            budget = budget_for(
                self.provider or "", active_reasoning,
                (cap.context_limit if cap and cap.context_limit else self.max_context),
            )
            lines.extend([
                f"  [b #3fb950]•[/] Status:          [b #3fb950]Detected[/]",
                f"  [b #58a6ff]•[/] Levels:          {', '.join(levels)}",
                f"  [b #58a6ff]•[/] Active Level:    [b white]{active_reasoning}[/]",
                f"  [b #58a6ff]•[/] Thinking Budget: [b #bc8cff]{budget:,} tokens[/]",
            ])
        else:
            lines.append("  [dim]• Status:          this model does not reason[/dim]")

        lines.append(f"\n[bold white]Pinned Files ({len(self.pinned_files)})[/]")
        if not self.pinned_files:
            lines.append("  [dim](Select files on the right to pin)[/dim]")
        else:
            for path, content in sorted(self.pinned_files.items()):
                c_tok = self._estimate_tokens(content)
                c_lines = len(content.splitlines())
                lines.append(f"  [b #3fb950]✓[/] [b white]{path}[/] [dim]({c_lines}L · {c_tok}t)[/dim]")

        return "\n".join(lines)

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog", classes="context-modal-dialog"):
            with Horizontal(id="modal-header"):
                yield Static("[bold white]Context Window Inspector & Workspace Picker[/]", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")

            with Horizontal(id="context-split-container"):
                with VerticalScroll(id="context-info-sidebar"):
                    yield Static(self._render_info_content(), id="context-info-content")

                with Vertical(id="context-tree-container"):
                    yield Static("[bold white]Workspace Files[/]", id="context-tree-header")
                    yield ContextDirectoryTree(
                        pathlib.Path(self.workdir),
                        pinned=set(self.pinned_files.keys()),
                        id="context-tree",
                    )

            with Horizontal(id="modal-footer"):
                yield Static(
                    "[#8b949e]Space[/] [#6e7681]Pin/Unpin[/]   [#8b949e]C[/] [#6e7681]Compact[/]   [#8b949e]U[/] [#6e7681]Unpin All[/]",
                    id="modal-footer-left",
                )
                bd = self._compute_breakdown()
                total_used = bd["total_used"]
                pct = min(100, int((total_used / max(1, self.max_context)) * 100))
                yield Static(f"[dim]{total_used:,} / {self.max_context:,} tokens ({pct}%)[/dim]", id="modal-footer-right")

    def _update_display(self) -> None:
        try:
            content = self._render_info_content()
            self.query_one("#context-info-content", Static).update(content)

            bd = self._compute_breakdown()
            total_used = bd["total_used"]
            pct = min(100, int((total_used / max(1, self.max_context)) * 100))

            self.query_one("#modal-footer-right", Static).update(
                f"[dim]{total_used:,} / {self.max_context:,} tokens ({pct}%)[/dim]"
            )
        except Exception:
            pass

    def _toggle_file_pin(self, file_path: pathlib.Path) -> None:
        try:
            rel = os.path.relpath(str(file_path), self.workdir).replace("\\", "/")
            if rel in self.pinned_files:
                del self.pinned_files[rel]
            else:
                content = ""
                try:
                    with open(str(file_path), "r", encoding="utf-8", errors="replace") as f:
                        content = f.read(150_000)
                except Exception:
                    content = ""
                self.pinned_files[rel] = content

            tree = self.query_one(ContextDirectoryTree)
            tree.pinned = set(self.pinned_files.keys())
            tree.refresh()
            self._update_display()
        except Exception:
            pass

    @on(DirectoryTree.FileSelected)
    def on_file_selected(self, event: DirectoryTree.FileSelected) -> None:
        event.stop()
        if event.path.is_file():
            self._toggle_file_pin(event.path)

    def action_toggle_pin(self) -> None:
        try:
            tree = self.query_one(ContextDirectoryTree)
            if tree.cursor_node and tree.cursor_node.data and hasattr(tree.cursor_node.data, "path"):
                if tree.cursor_node.data.path.is_file():
                    self._toggle_file_pin(tree.cursor_node.data.path)
        except Exception:
            pass

    def action_unpin_all(self) -> None:
        self.pinned_files.clear()
        try:
            tree = self.query_one(ContextDirectoryTree)
            tree.pinned = set()
            tree.refresh()
        except Exception:
            pass
        self._update_display()

    def action_compact_now(self) -> None:
        app = getattr(self, "app", None)
        self.dismiss(self.pinned_files)
        if app and hasattr(app, "_cmd_compact"):
            try:
                app.call_after_refresh(app._cmd_compact)
            except Exception:
                pass

    def action_dismiss_modal(self) -> None:
        self.dismiss(self.pinned_files)

