"""TODO preview bar widget positioned above #input-card."""

from __future__ import annotations

from typing import Any, List

from rich.text import Text
from textual.widgets import Static


class TodoPreviewBar(Static):
    """TODO preview bar positioned directly above #input-card, showing max 3 items with scroll."""

    DEFAULT_CSS = """
    TodoPreviewBar {
        width: 100%;
        height: auto;
        max-height: 4;
        background: #161b22;
        border: none;
        border-bottom: solid #21262d;
        padding: 0 2 0 2;
        margin: 0;
        scrollbar-size-vertical: 0;
        scrollbar-size-horizontal: 0;
    }
    """

    def __init__(self, **kwargs):
        kwargs.setdefault("id", "todo-preview-bar")
        super().__init__(**kwargs)
        self.steps: List[Any] = []

    def update_steps(self, steps: List[Any]) -> None:
        self.steps = steps
        if not self.steps:
            self.styles.display = "none"
            self.update("")
            return

        self.styles.display = "block"
        t = Text()
        t.append("\n")
        for idx, s in enumerate(self.steps, 1):
            if isinstance(s, dict):
                is_done = s.get("done", False)
                step_text = s.get("text", "")
            else:
                step_text = str(s)
                is_done = (idx == 1)

            if is_done:
                t.append("  ● ", style="bold #7ee787")
                t.append(f"{step_text}", style="bold #e6edf3")
            else:
                t.append("  ○ ", style="#8b949e")
                t.append(f"{step_text}", style="#8b949e")

            if idx < len(self.steps):
                t.append("\n")

        self.update(t)
