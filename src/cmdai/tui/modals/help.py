from typing import Any, Dict, List, Optional, Tuple
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option

COMMANDS_DOC: Dict[str, str] = {
    "/help": "Browse commands by category — enter opens, enter runs",
    "/new": "Start a fresh conversation — previous stays saved in /sessions",
    "/models": "Open model picker and switch engines (Local + 33 API providers)",
    "/hf": "Browse and download GGUF models from Hugging Face (/pull, /installmodels)",
    "/voice": "Voice models, language, and optional voice package settings (/voicemodel)",
    "/modelinfo": "Details of the currently loaded model: arch, context, thinking support",
    "/mode": "Toggle/cycle agent execution mode (auto / plan / code)",
    "/thinking": "Show or set thinking level (/thinking low/medium/high/off)",
    "/sessions": "Browse, reopen or delete auto-saved conversations",
    "/tunnel": "Open Rust Web UI & Cloudflare Quick Tunnel with QR code for phone ↔ PC remote control (/tunel)",
    "/share": "Pick & share a session (read-only HTML) in a separate terminal with QR code (remembers last selection)",
    "/live": "Stream current session live in read-only spectate mode with QR code (/spectate, /live stop)",
    "/unshare": "Stop active session sharing terminal(s)",
    "/browser": "Headless CDP Browser Control (on | off | open <url> | status | close)",
    "/bg": "Background tasks & running subagents manager (Ctrl+B)",
    "/todo": "Project tasks & TODO checklist manager",
    "/loop": "Run a recurring or delayed prompt with input lock (/loop 5m <prompt> | list | stop — Esc ×2 to stop)",
    "/diff": "Review working changes in a modal (read-only, opens commit)",
    "/tools": "Inspect built-in agent tools and toggle them on or off",
    "/checkpoints": "Browse workspace checkpoints, inspect diffs, or restore state",
    "/verify": "Open verification modal to run detected project tests or syntax checks",
    "/editor": "Open terminal code editor in a new window",
    "/revert": "Revert file modifications from current turn",
    "/branch": "Create or checkout git branch",
    "/worktree": "Manage isolated git worktrees (list | create [name] | merge <name> | remove <name>)",
    "/git": "Open the git window in a new terminal",
    "/commit": "Write a commit message and commit staged changes in a modal",
    "/summarizing": "Summarize conversation history into a compact context handoff",
    "/summarize": "Alias for /summarizing",
    "/ctx": "Inspect context token usage and manage pinned files",
    "/map": "Preview the AST Repo Map sent to the model",
    "/stats": "Session statistics: tokens, response speeds, tool counts",
    "/usage": "Global usage analytics, activity heatmap, streaks & model breakdown",
    "/params": "View or set generation parameters: temp, top_p, max_tokens",
    "/loader": "Select GGUF backend loader (CPU / CUDA / Vulkan)",
    "/add": "Pin files to conversation context",
    "/drop": "Remove pinned files from conversation context",
    "/mcp": "MCP servers status and configuration",
    "/custom": "Create or manage custom slash commands (.cmdaicode/commands/*.md) and hooks",
    "/plugins": "Enable, disable, create or delete local plugins (.cmdaicode/plugins)",
    "/memory": "View and manage cross-session project memory (.cmdaicode/memory.md)",
    "/rules": "View and edit project instructions (AGENTS.md)",
    "/settings": "Configure application settings",
    "/changelog": "Show GitHub releases changelog",
    "/update": "Pull the latest code",
    "/updatesettings": "Automatic updates: on/off, check interval",
    "/cd": "Change current working directory (/cd <path>)",
    "/exit": "Exit CMDAI",
}

SHORTCUTS_DOC: Dict[str, Dict[str, str]] = {
    "Ctrl+C": {
        "title": "Cancel / Interrupt",
        "desc": "Interrupt active model generation or terminate running process",
        "detail": (
            "[bold white]Shortcut:[/] [b #58a6ff]Ctrl+C[/]\n\n"
            "[bold white]Action:[/] [bold #e6edf3]Interrupt Generation / Cancel Command[/]\n\n"
            "[bold white]Description:[/] Immediately aborts active model generation, stops live streamed tokens, "
            "or sends a cancellation interrupt to any running terminal command or background task."
        ),
    },
    "Escape": {
        "title": "Cancel / Abort / Close",
        "desc": "Abort generation, dismiss modal dialog, or unfocus",
        "detail": (
            "[bold white]Shortcut:[/] [b #58a6ff]Escape[/] \n\n"
            "[bold white]Action:[/] [bold #e6edf3]Abort Generation / Dismiss Modal[/]\n\n"
            "[bold white]Description:[/] Press Escape to dismiss the current modal dialog or cancel autocomplete suggestions. "
            "Pressing Escape during generation stops the current turn safely without losing history."
        ),
    },
    "Shift+Tab": {
        "title": "Cycle Agent Mode",
        "desc": "Cycle execution mode between auto, plan, and ask",
        "detail": (
            "[bold white]Shortcut:[/] [b #58a6ff]Shift+Tab[/] (or [b #58a6ff]Backtab[/])\n\n"
            "[bold white]Action:[/] [bold #e6edf3]Cycle Agent Execution Mode[/]\n\n"
            "[bold white]Description:[/] Cycles the autonomous mode:\n"
            "  • [b #7ee787]auto[/]: The agent executes file modifications and tool steps autonomously.\n"
            "  • [b #d29922]plan[/]: The agent creates and refines execution plans before applying code edits.\n"
            "  • [b #58a6ff]ask[/]: The agent requests interactive user approval before running write tools."
        ),
    },
    "Ctrl+T": {
        "title": "Cycle Thinking Level",
        "desc": "Cycle reasoning level: off, low, medium, high, max",
        "detail": (
            "[bold white]Shortcut:[/] [b #58a6ff]Ctrl+T[/]\n\n"
            "[bold white]Action:[/] [bold #e6edf3]Cycle Reasoning / Thinking Effort[/]\n\n"
            "[bold white]Description:[/] For reasoning-capable models (e.g. Gemini 2.5, Claude 3.7, o1/o3, deepseek-r1), "
            "cycles the thinking effort between [dim]off[/], [b #58a6ff]low[/], [b #58a6ff]medium[/], [b #58a6ff]high[/], and [b #58a6ff]max[/]."
        ),
    },
    "Ctrl+B": {
        "title": "Send to Background",
        "desc": "Detach running command or task into background process",
        "detail": (
            "[bold white]Shortcut:[/] [b #58a6ff]Ctrl+B[/]\n\n"
            "[bold white]Action:[/] [bold #e6edf3]Send Command to Background[/]\n\n"
            "[bold white]Description:[/] Detaches a long-running terminal command (e.g. dev servers, builds) to continue "
            "executing as an asynchronous background task so you can continue chatting."
        ),
    },
    "Enter": {
        "title": "Submit / Execute",
        "desc": "Send prompt message or execute selected slash command",
        "detail": (
            "[bold white]Shortcut:[/] [b #58a6ff]Enter[/]\n\n"
            "[bold white]Action:[/] [bold #e6edf3]Submit Prompt or Execute Command[/]\n\n"
            "[bold white]Description:[/] Sends the typed message to the agent, executes the highlighted slash command, "
            "or confirms choices in active modals and dialogs."
        ),
    },
    "Shift+Enter": {
        "title": "Insert Newline",
        "desc": "Add a new line in the prompt editor without sending",
        "detail": (
            "[bold white]Shortcut:[/] [b #58a6ff]Shift+Enter[/]\n\n"
            "[bold white]Action:[/] [bold #e6edf3]Insert Newline in Prompt[/]\n\n"
            "[bold white]Description:[/] Inserts a line break into the prompt box, allowing you to compose formatted, multi-line instructions."
        ),
    },
    "Up / Down": {
        "title": "Navigate Hints / History",
        "desc": "Browse autocomplete command hints or previous inputs",
        "detail": (
            "[bold white]Shortcut:[/] [b #58a6ff]Up / Down[/]\n\n"
            "[bold white]Action:[/] [bold #e6edf3]Navigate Autocomplete Hints / History[/]\n\n"
            "[bold white]Description:[/] When slash command hints are shown, moves selection up/down. Otherwise navigates through prompt history."
        ),
    },
    "PageUp / PageDown": {
        "title": "Page Scroll Chat",
        "desc": "Scroll conversation viewport up or down by one full page",
        "detail": (
            "[bold white]Shortcut:[/] [b #58a6ff]PageUp / PageDown[/]\n\n"
            "[bold white]Action:[/] [bold #e6edf3]Page Scroll Chat[/]\n\n"
            "[bold white]Description:[/] Scrolls the conversation viewport up or down by a full screen page."
        ),
    },
    "Home / End": {
        "title": "Jump to Start / End of Chat",
        "desc": "Scroll directly to the beginning or latest message in chat",
        "detail": (
            "[bold white]Shortcut:[/] [b #58a6ff]Home / End[/]\n\n"
            "[bold white]Action:[/] [bold #e6edf3]Jump to Beginning / End of History[/]\n\n"
            "[bold white]Description:[/] Home jumps to the very first turn of the conversation; End scrolls to the most recent turn and resumes auto-scroll."
        ),
    },
    "Ctrl+Up / Ctrl+Down": {
        "title": "Scroll Chat Line by Line",
        "desc": "Smooth scroll conversation history up or down one line (also Shift+Up/Down)",
        "detail": (
            "[bold white]Shortcut:[/] [b #58a6ff]Ctrl+Up / Ctrl+Down[/] (or [b #58a6ff]Shift+Up / Shift+Down[/])\n\n"
            "[bold white]Action:[/] [bold #e6edf3]Scroll Line by Line[/]\n\n"
            "[bold white]Description:[/] Nudges the chat viewport up or down by a single line for precise reading."
        ),
    },
}

def _get_live_shortcuts_doc() -> Dict[str, Dict[str, str]]:
    """Return SHORTCUTS_DOC merged with live user-configured keybinds."""
    docs: Dict[str, Dict[str, str]] = {}
    try:
        from ...core.keybinds import KEYBIND_SPECS, format_key_display, get_effective_keybinds
        from ...core.settings import get_settings

        eff = get_effective_keybinds(get_settings())
        for spec in KEYBIND_SPECS:
            kb_id = spec["id"]
            cur = eff.get(kb_id, spec["default"])
            key_disp = format_key_display(cur) if cur != "none" else "Disabled (none)"
            def_disp = format_key_display(spec["default"])
            entry_key = f"{spec['label']} [{key_disp}]"
            docs[entry_key] = {
                "title": spec["label"],
                "desc": spec["desc"],
                "detail": (
                    f"[bold white]Shortcut:[/] [b #58a6ff]{key_disp}[/]  "
                    f"[dim](default: {def_disp})[/]\n\n"
                    f"[bold white]Action:[/] [bold #e6edf3]{spec['label']}[/]\n\n"
                    f"[bold white]Description:[/] {spec['desc']}\n\n"
                    "[dim]Configure in /settings → Keybinds.[/]"
                ),
            }
    except Exception:
        pass

    fixed_keys = (
        "Ctrl+C",
        "Escape",
        "Enter",
        "Shift+Enter",
        "Up / Down",
        "PageUp / PageDown",
        "Home / End",
        "Ctrl+Up / Ctrl+Down",
    )
    for k in fixed_keys:
        if k in SHORTCUTS_DOC:
            docs[k] = SHORTCUTS_DOC[k]
    return docs


HELP_CATEGORIES: List[Tuple[str, List[str]]] = [
    ("Chat & Sessions", ["/new", "/help", "/sessions", "/summarizing", "/stats", "/usage", "/live", "/share", "/tunnel"]),
    ("Code Agent & Git", ["/editor", "/git", "/diff", "/commit", "/verify", "/checkpoints", "/branch", "/worktree", "/todo", "/loop", "/bg", "/mode", "/tools", "/browser"]),
    ("Context & Files", ["/cd", "/add", "/drop", "/ctx", "/map", "/memory", "/rules"]),
    ("Model & Reasoning", ["/models", "/hf", "/voice", "/modelinfo", "/params", "/thinking"]),
    ("Configuration & Engine", ["/settings", "/loader", "/update", "/updatesettings", "/changelog", "/mcp", "/custom", "/plugins", "/exit"]),
    ("Keyboard Shortcuts", list(SHORTCUTS_DOC.keys())),
]


class _HelpSearchInput(Input):
    """Search box that forwards up/down/enter directly to HelpCommandsModal."""

    def on_key(self, event: events.Key) -> None:
        modal = self.screen
        if not isinstance(modal, HelpCommandsModal):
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
            modal.action_select_item()


class HelpCommandsModal(ModalScreen[Optional[str]]):

    BINDINGS = [
        Binding("escape", "back", "Back"),
        Binding("enter", "select_item", "Run"),
        Binding("up", "cursor_up", "Up", show=False),
        Binding("down", "cursor_down", "Down", show=False),
    ]

    def __init__(self, category: str = "", **kwargs):
        super().__init__(**kwargs)
        self.category = category
        self._shortcuts_doc = _get_live_shortcuts_doc()
        self._all_commands: List[Tuple[str, str]] = []
        for cat_name, cmds in HELP_CATEGORIES:
            pool_cmds = list(self._shortcuts_doc.keys()) if cat_name == "Keyboard Shortcuts" else cmds
            for c in pool_cmds:
                self._all_commands.append((cat_name, c))
        self.filtered = list(self._all_commands)

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog"):
            with Horizontal(id="modal-header"):
                title = f"Help — {self.category}" if self.category else "All commands"
                yield Static(f"[bold white]{title}[/]", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            is_sc = (self.category == "Keyboard Shortcuts")
            placeholder = "Search shortcuts..." if is_sc else "Search commands..."
            yield _HelpSearchInput(placeholder=placeholder, id="modal-search")
            yield OptionList(id="modal-list")

    def on_mount(self) -> None:
        self._refresh_options()
        self.set_timer(0.05, lambda: self.query_one("#modal-search", Input).focus())

    def _refresh_options(self, query: str = "") -> None:
        ol = self.query_one("#modal-list", OptionList)
        ol.clear_options()
        q = query.lower().strip()
        is_sc = (self.category == "Keyboard Shortcuts")
        if self.category:
            pool = [(cat, c) for cat, c in self._all_commands if cat == self.category]
        else:
            pool = self._all_commands

        if is_sc:
            self.filtered = [
                (cat, c) for cat, c in pool
                if q in c.lower() or q in self._shortcuts_doc.get(c, {}).get("title", "").lower()
                or q in self._shortcuts_doc.get(c, {}).get("desc", "").lower()
            ]
        else:
            self.filtered = [
                (cat, c) for cat, c in pool
                if q in c.lower() or q in COMMANDS_DOC.get(c, "").lower()
            ]

        if not self.filtered:
            ol.add_option(Option("[dim](no matching items)[/dim]", id="opt_none"))
        else:
            prev_cat = None
            for idx, (cat, c) in enumerate(self.filtered):
                if cat != prev_cat and not self.category:
                    ol.add_option(Option(Text(cat, style="dim", no_wrap=True, overflow="ellipsis"), id=f"cat_{cat}"))
                    prev_cat = cat
                row = Text(no_wrap=True, overflow="ellipsis")
                row.append(f"  {c}", style="bold #58a6ff")
                if is_sc:
                    ol.add_option(Option(row, id=f"sc_{c}"))
                else:
                    ol.add_option(Option(row, id=f"hc_{c}"))
            ol.highlighted = 0

    @on(Input.Changed, "#modal-search")
    def on_search_changed(self, event: Input.Changed) -> None:
        self._refresh_options(event.value)

    @on(Input.Submitted, "#modal-search")
    def on_search_submitted(self, event: Input.Submitted) -> None:
        self.action_select_item()

    @on(OptionList.OptionSelected, "#modal-list")
    def on_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.action_select_item()

    def action_cursor_up(self) -> None:
        self.query_one("#modal-list", OptionList).action_cursor_up()

    def action_cursor_down(self) -> None:
        self.query_one("#modal-list", OptionList).action_cursor_down()

    def action_back(self) -> None:
        self.dismiss(None)

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)

    def action_select_item(self) -> None:
        ol = self.query_one("#modal-list", OptionList)
        idx = ol.highlighted
        if idx is None:
            return
        try:
            opt = ol.get_option_at_index(idx)
        except Exception:
            return
        if opt and opt.id:
            if opt.id.startswith("sc_"):
                sc_key = opt.id[3:]
                sc_info = self._shortcuts_doc.get(sc_key, {})
                title = f"Keyboard Shortcut: {sc_info.get('title', sc_key)}"
                detail_text = sc_info.get("detail", f"Shortcut: {sc_key}")
                self.app.push_screen(InfoModal(title=title, body=detail_text))
            elif opt.id.startswith("hc_"):
                cmd = opt.id[3:]
                desc = COMMANDS_DOC.get(cmd, "")
                run_target = "" if cmd == "/help" else cmd
                self.app.push_screen(
                    InfoModal(title=cmd, body=desc, run_cmd=run_target),
                    self._on_info_done,
                )

    def _on_info_done(self, cmd: Optional[str]) -> None:
        if cmd:
            self.dismiss(cmd)


class HelpModal(ModalScreen[Optional[str]]):

    BINDINGS = [
        Binding("escape", "dismiss_modal", "Close"),
        Binding("enter", "select_item", "Open"),
        Binding("up", "cursor_up", "Up", show=False),
        Binding("down", "cursor_down", "Down", show=False),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog"):
            with Horizontal(id="modal-header"):
                yield Static("[bold white]Help[/]", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield OptionList(id="modal-list")

    def on_mount(self) -> None:
        ol = self.query_one("#modal-list", OptionList)
        ol.clear_options()
        sc_len = len(_get_live_shortcuts_doc())
        for cat_name, cmds in HELP_CATEGORIES:
            row = Text(no_wrap=True, overflow="ellipsis")
            row.append(f"  {cat_name:<28}", style="bold #58a6ff")
            cnt = sc_len if cat_name == "Keyboard Shortcuts" else len(cmds)
            row.append(f"{cnt}", style="dim")
            ol.add_option(Option(row, id=f"cat_{cat_name}"))
        ol.highlighted = 0
        self.set_timer(0.05, lambda: ol.focus())

    @on(OptionList.OptionSelected, "#modal-list")
    def on_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.action_select_item()

    def action_cursor_up(self) -> None:
        self.query_one("#modal-list", OptionList).action_cursor_up()

    def action_cursor_down(self) -> None:
        self.query_one("#modal-list", OptionList).action_cursor_down()

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)

    def action_select_item(self) -> None:
        ol = self.query_one("#modal-list", OptionList)
        idx = ol.highlighted
        if idx is None or not (0 <= idx < len(HELP_CATEGORIES)):
            return
        cat_name = HELP_CATEGORIES[idx][0]
        self.app.push_screen(HelpCommandsModal(cat_name), self._on_command_chosen)

    def _on_command_chosen(self, cmd: Optional[str]) -> None:
        if cmd:
            self.dismiss(cmd)


class InfoModal(ModalScreen[Optional[str]]):

    BINDINGS = [
        Binding("escape", "dismiss_modal", "Close"),
        Binding("enter", "activate_default", "Close", show=False),
    ]

    DEFAULT_CSS = """
    InfoModal #modal-body {
        color: #c9d1d9;
    }
    InfoModal #info-run-btn {
        width: 100%;
        height: 1;
        min-height: 1;
        margin-top: 1;
        background: #1b3826;
        color: #7ee787;
        border: none !important;
        text-style: bold;
    }
    InfoModal #info-run-btn:hover,
    InfoModal #info-run-btn:focus {
        background: #234730;
        color: #ffffff;
        border: none !important;
    }
    """

    def __init__(self, title: str, body: str, run_cmd: str = "", **kwargs):
        super().__init__(**kwargs)
        self._title = title
        self._body = body
        self._run_cmd = run_cmd

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog"):
            with Horizontal(id="modal-header"):
                yield Static(f"[bold white]{self._title}[/]", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            with VerticalScroll(id="modal-scroll"):
                yield Static(self._body, id="modal-body")
            if self._run_cmd:
                yield Button(f"Run {self._run_cmd}", id="info-run-btn")

    @on(Button.Pressed, "#info-run-btn")
    def on_run_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(self._run_cmd)

    def action_activate_default(self) -> None:
        self.dismiss(self._run_cmd or None)

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)
