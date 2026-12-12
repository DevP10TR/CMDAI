from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option


class ActionMenuModal(ModalScreen[str]):

    BINDINGS = [
        Binding("escape", "cancel", "Close"),
        Binding("enter", "select_action", "Execute"),
        Binding("1", "pick_1", "Copy", show=False),
        Binding("2", "pick_2", "Revert", show=False),
        Binding("3", "pick_3", "Delete", show=False),
    ]

    ACTIONS = [
        ("copy", "Copy user message"),
        ("revert", "Revert turn & restore prompt to input (undo)"),
        ("delete", "Delete entire turn (user + response)"),
    ]

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._closed = False

    def _finish(self, action: str) -> None:
        """Dismiss exactly once.

        Enter (OptionList selects) and a click / double click can both post
        OptionSelected; a second dismiss pops the screen underneath the menu.
        """
        if self._closed:
            return
        self._closed = True
        try:
            self.dismiss(action)
        except Exception:
            pass

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog"):
            with Horizontal(id="modal-header"):
                yield Static("Message Actions", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield OptionList(
                Option("  Copy user message"),
                Option("  Revert turn & restore prompt to input (undo)"),
                Option("  Delete entire turn (user + response)"),
                id="modal-list",
            )

    def action_cancel(self) -> None:
        self._finish("")

    def action_pick_1(self) -> None:
        self._finish("copy")

    def action_pick_2(self) -> None:
        self._finish("revert")

    def action_pick_3(self) -> None:
        self._finish("delete")

    def action_select_action(self) -> None:
        try:
            ol = self.query_one("#modal-list", OptionList)
            if ol.highlighted is not None and ol.highlighted < len(self.ACTIONS):
                self._finish(self.ACTIONS[ol.highlighted][0])
        except Exception:
            return

    @on(OptionList.OptionSelected)
    def on_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.action_select_action()
