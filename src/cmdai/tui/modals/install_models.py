"""Hugging Face GGUF browser, RAM-fit estimator, and resumable downloader modals."""

from __future__ import annotations

import os
import threading
from typing import Any, Dict, List, Optional

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option

from ...core.hf_hub import (
    download_gguf_model,
    format_bytes,
    get_curated_repos,
    get_system_ram_gb,
    list_repo_gguf_files,
    search_hf_models,
)


def _render_ascii_bar(percent: float, width: int = 30) -> str:
    pct = max(0.0, min(100.0, float(percent or 0.0)))
    filled = int(round((pct / 100.0) * width))
    empty = max(0, width - filled)
    return f"[#58a6ff]{'█' * filled}[/][#21262d]{'░' * empty}[/]"


class HFRepoFilesModal(ModalScreen[Optional[str]]):
    """Browse GGUF quantizations inside one Hugging Face repository and download one."""

    BINDINGS = [
        Binding("escape", "cancel_or_close", "Back / Cancel"),
    ]

    DEFAULT_CSS = """
    HFRepoFilesModal #hf-subtitle {
        color: #8b949e;
        height: auto;
        margin: 0 0 1 0;
    }
    HFRepoFilesModal #hf-progress-panel {
        height: auto;
        border-top: solid #21262d;
        padding: 1 0 0 0;
        margin: 1 0 0 0;
        display: none;
    }
    HFRepoFilesModal #hf-progress-panel.visible {
        display: block;
    }
    HFRepoFilesModal #hf-progress-text {
        color: #e6edf3;
        height: auto;
    }
    HFRepoFilesModal #hf-progress-bar {
        color: #58a6ff;
        height: 1;
        margin-top: 1;
    }
    HFRepoFilesModal #hf-cancel-btn {
        width: 100%;
        height: 1;
        min-height: 1;
        margin-top: 1;
        background: #3a1d20;
        color: #f85149;
        border: none !important;
        text-style: bold;
        display: none;
    }
    HFRepoFilesModal #hf-cancel-btn.visible {
        display: block;
    }
    HFRepoFilesModal #hf-cancel-btn:hover,
    HFRepoFilesModal #hf-cancel-btn:focus {
        background: #4d2529;
        color: #ffffff;
        border: none !important;
    }
    """

    def __init__(self, repo_id: str, repo_label: str = ""):
        super().__init__()
        self.repo_id = repo_id
        self.repo_label = repo_label or repo_id
        self.files: List[Dict[str, Any]] = []
        self._downloading = False
        self._cancelled = False
        self._active_resp: Any = None

    def compose(self) -> ComposeResult:
        ram_gb = get_system_ram_gb()
        with Vertical(id="modal-dialog"):
            with Horizontal(id="modal-header"):
                yield Static(f"Hugging Face GGUF  ·  {self.repo_id}", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield Static(
                f"System RAM: [b #3fb950]{ram_gb:.1f} GB[/]  ·  Loading repository files...",
                id="hf-subtitle",
                markup=True,
            )
            yield OptionList(id="modal-list")
            with Vertical(id="hf-progress-panel"):
                yield Static("", id="hf-progress-text", markup=True)
                yield Static("", id="hf-progress-bar", markup=True)
                yield Button("Cancel download", id="hf-cancel-btn")

    def on_mount(self) -> None:
        app_ref = self.app
        threading.Thread(target=self._load_files_worker, args=(app_ref,), daemon=True).start()

    def _safe_call(self, app_ref: Any, fn: Any, *args: Any) -> None:
        try:
            if app_ref is not None and self.is_mounted:
                app_ref.call_from_thread(fn, *args)
        except Exception:
            pass

    def _load_files_worker(self, app_ref: Any) -> None:
        try:
            files = list_repo_gguf_files(self.repo_id)
            self._safe_call(app_ref, self._populate_files, files, None)
        except Exception as exc:
            self._safe_call(app_ref, self._populate_files, [], str(exc))

    def _populate_files(self, files: List[Dict[str, Any]], error: Optional[str]) -> None:
        subtitle = self.query_one("#hf-subtitle", Static)
        ol = self.query_one("#modal-list", OptionList)
        ol.clear_options()

        ram_gb = get_system_ram_gb()
        if error:
            subtitle.update(f"[#f85149]Failed to load files: {error}[/]")
            return

        self.files = files
        if not files:
            subtitle.update(f"System RAM: {ram_gb:.1f} GB  ·  [#d29922]No .gguf files found in this repo.[/]")
            return

        subtitle.update(
            f"System RAM: [b #3fb950]{ram_gb:.1f} GB[/]  ·  {len(files)} GGUF file(s) available"
        )
        for entry in files:
            quant = str(entry.get("quant", "GGUF"))[:8]
            fname = str(entry.get("filename", ""))
            short_fname = fname if len(fname) <= 32 else fname[:29] + "..."
            size_bytes = int(entry.get("size_bytes") or 0)
            if size_bytes > 0:
                sz = f"{size_bytes / (1024 * 1024):,.0f} MB"
            else:
                sz = str(entry.get("size_str", "?"))
            fit = entry.get("ram_fit", {})
            fit_label = str(fit.get("label", "Unknown"))
            fit_color = str(fit.get("color", "#8b949e"))
            q_color = "#d29922" if entry.get("is_mmproj") else "#58a6ff"

            row = Text(no_wrap=True, overflow="ellipsis")
            row.append(f"  {quant:<8} ", style=f"bold {q_color}")
            row.append(f"{short_fname:<32} ", style="white")
            row.append(f"{sz:>10}  ", style="#8b949e")
            row.append(fit_label, style=fit_color)
            ol.add_option(Option(row, id=entry["rfilename"]))
        ol.highlighted = 0
        ol.focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if self._downloading:
            return
        selected_rfile = str(event.option.id or "")
        match = next((f for f in self.files if f.get("rfilename") == selected_rfile), None)
        if not match:
            return
        self._start_download(match)

    def _start_download(self, entry: Dict[str, Any]) -> None:
        self._downloading = True
        self._cancelled = False
        self._active_resp = None
        panel = self.query_one("#hf-progress-panel", Vertical)
        panel.add_class("visible")
        self.query_one("#hf-cancel-btn", Button).add_class("visible")
        self.query_one("#hf-progress-text", Static).update(
            f"Connecting to Hugging Face for [b #e6edf3]{entry['filename']}[/]..."
        )
        self.query_one("#hf-progress-bar", Static).update(_render_ascii_bar(0.0))
        self.query_one("#modal-esc", Static).update("[dim]esc: cancel[/]")
        app_ref = self.app
        threading.Thread(target=self._download_worker, args=(entry, app_ref), daemon=True).start()

    def _download_worker(self, entry: Dict[str, Any], app_ref: Any) -> None:
        def _on_prog(info: Dict[str, Any]) -> None:
            self._safe_call(app_ref, self._update_progress_ui, info)

        def _on_resp(resp: Any) -> None:
            self._active_resp = resp

        try:
            dest_path = download_gguf_model(
                repo_id=self.repo_id,
                rfilename=entry["rfilename"],
                on_progress=_on_prog,
                is_cancelled=lambda: self._cancelled,
                on_response=_on_resp,
                remove_partial_on_cancel=True,
            )
            self._safe_call(app_ref, self._finish_download, dest_path, None)
        except InterruptedError:
            self._safe_call(app_ref, self._finish_download, None, "Download cancelled.")
        except Exception as exc:
            self._safe_call(app_ref, self._finish_download, None, str(exc))
        finally:
            self._active_resp = None

    def _update_progress_ui(self, info: Dict[str, Any]) -> None:
        if self._cancelled:
            return
        pct = float(info.get("percent") or 0.0)
        done_s = format_bytes(int(info.get("downloaded_bytes") or 0))
        tot_b = int(info.get("total_bytes") or 0)
        tot_s = format_bytes(tot_b) if tot_b > 0 else "?"
        spd_b = float(info.get("speed_bps") or 0.0)
        spd_s = f"{spd_b / (1024 * 1024):.1f} MB/s" if spd_b > 0 else "-- MB/s"
        eta = int(info.get("eta_sec") or 0)
        eta_s = f"{eta // 60}m {eta % 60:02d}s" if eta >= 60 else (f"{eta}s" if eta > 0 else "--")
        self.query_one("#hf-progress-text", Static).update(
            f"Downloading [b #e6edf3]{info.get('filename', '')}[/]  ·  "
            f"{done_s} / {tot_s}  ·  [b #3fb950]{spd_s}[/]  ·  ETA {eta_s}"
        )
        self.query_one("#hf-progress-bar", Static).update(
            f"{_render_ascii_bar(pct)}  [b #e6edf3]{pct:5.1f}%[/]"
        )

    def _finish_download(self, dest_path: Optional[str], error: Optional[str]) -> None:
        self._downloading = False
        self._active_resp = None
        try:
            self.query_one("#hf-cancel-btn", Button).remove_class("visible")
        except Exception:
            pass
        if dest_path:
            self.app.notify(
                f"Downloaded {os.path.basename(dest_path)} to models/.",
                title="Model Installed",
                timeout=4.0,
            )
            self.dismiss(dest_path)
            return

        panel = self.query_one("#hf-progress-panel", Vertical)
        panel.add_class("visible")
        self.query_one("#hf-progress-text", Static).update(f"[#f85149]{error}[/]")
        self.query_one("#hf-progress-bar", Static).update("")
        self.query_one("#modal-esc", Static).update("[dim]esc[/]")

    @on(Button.Pressed, "#hf-cancel-btn")
    def on_cancel_btn_pressed(self) -> None:
        self.action_cancel_or_close()

    def action_cancel_or_close(self) -> None:
        if self._downloading:
            self._cancelled = True
            try:
                self.query_one("#hf-progress-text", Static).update("[#d29922]Cancelling download...[/]")
            except Exception:
                pass
            resp = self._active_resp
            if resp is not None:
                try:
                    resp.close()
                except Exception:
                    pass
            return
        self.dismiss(None)


class InstallModelsModal(ModalScreen[Optional[str]]):
    """Hugging Face GGUF browser and local importer modal."""

    BINDINGS = [
        Binding("escape", "close_modal", "Close"),
        Binding("ctrl+s", "toggle_sort", "Toggle Sort", priority=True),
        Binding("ctrl+f", "import_local", "Import Local .gguf", priority=True),
    ]

    DEFAULT_CSS = """
    InstallModelsModal #install-status {
        color: #8b949e;
        height: auto;
        margin: 0 0 1 0;
    }
    """

    def __init__(self, initial_query: str = ""):
        super().__init__()
        self.initial_query = initial_query.strip()
        self._repos: List[Dict[str, Any]] = []
        self._search_timer = None
        self._search_seq = 0
        self._sort_mode = "trendingScore"

    def compose(self) -> ComposeResult:
        ram_gb = get_system_ram_gb()
        with Vertical(id="modal-dialog"):
            with Horizontal(id="modal-header"):
                yield Static("Hugging Face GGUF Installer", id="modal-title")
                yield Static("[dim]esc[/]", id="modal-esc")
            yield Input(
                value=self.initial_query,
                placeholder="Search Hugging Face GGUF models (e.g. qwen 7b, llama 3.2, gemma, deepseek)...",
                id="modal-search",
            )
            yield Static(
                f"System RAM: [b #3fb950]{ram_gb:.1f} GB[/]  ·  Trending GGUF",
                id="install-status",
                markup=True,
            )
            yield OptionList(id="modal-list")
            with Horizontal(id="modal-footer"):
                yield Static(
                    "[#8b949e]Ctrl+S[/] [#6e7681]Sort: Trending[/]   [#8b949e]Ctrl+F[/] [#6e7681]Import local .gguf[/]",
                    id="modal-footer-left",
                )
                yield Static("", id="modal-footer-right")

    def on_mount(self) -> None:
        search_input = self.query_one("#modal-search", Input)
        search_input.focus()
        if self.initial_query:
            self._trigger_remote_search(self.initial_query)
        else:
            ram_gb = get_system_ram_gb()
            self.query_one("#install-status", Static).update(
                f"System RAM: [b #3fb950]{ram_gb:.1f} GB[/]  ·  Loading trending GGUF models..."
            )
            self._trigger_remote_search("")

    def action_toggle_sort(self) -> None:
        self._sort_mode = "downloads" if self._sort_mode == "trendingScore" else "trendingScore"
        sort_lbl = "Downloads" if self._sort_mode == "downloads" else "Trending"
        try:
            self.query_one("#modal-footer-left", Static).update(
                f"[#8b949e]Ctrl+S[/] [#6e7681]Sort: {sort_lbl}[/]   [#8b949e]Ctrl+F[/] [#6e7681]Import local .gguf[/]"
            )
        except Exception:
            pass
        q = self.query_one("#modal-search", Input).value.strip()
        self._trigger_remote_search(q)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id != "modal-search":
            return
        query = event.value.strip()
        if self._search_timer is not None:
            try:
                self._search_timer.stop()
            except Exception:
                pass
            self._search_timer = None

        if not query:
            self._search_seq += 1
            self._trigger_remote_search("")
            return

        self.query_one("#install-status", Static).update(
            f"Searching Hugging Face for [b #58a6ff]{query}[/]..."
        )
        self._search_timer = self.set_timer(0.45, lambda q=query: self._trigger_remote_search(q))

    def _trigger_remote_search(self, query: str) -> None:
        self._search_seq += 1
        seq = self._search_seq
        sort_mode = self._sort_mode
        app_ref = self.app
        threading.Thread(
            target=self._search_worker,
            args=(query, seq, sort_mode, app_ref),
            daemon=True,
        ).start()

    def _search_worker(self, query: str, seq: int, sort_mode: str, app_ref: Any) -> None:
        def _dispatch(repos_arg: List[Dict[str, Any]], err_arg: Optional[str]) -> None:
            try:
                if app_ref is not None and self.is_mounted:
                    app_ref.call_from_thread(self._apply_search_results, seq, query, repos_arg, err_arg)
            except Exception:
                pass

        try:
            if not query:
                merged = search_hf_models(query="", limit=15, sort=sort_mode)
            else:
                remote = search_hf_models(query=query, limit=15, sort=sort_mode)
                curated = get_curated_repos(query)
                seen = {r["repo_id"].lower() for r in remote}
                merged = list(remote)
                for item in curated:
                    if item["repo_id"].lower() not in seen:
                        merged.append(item)
                if sort_mode == "downloads":
                    merged.sort(key=lambda r: int(r.get("downloads") or 0), reverse=True)
            _dispatch(merged, None)
        except Exception as exc:
            fallback = get_curated_repos(query)[:10]
            _dispatch(fallback, str(exc))

    def _apply_search_results(
        self,
        seq: int,
        query: str,
        repos: List[Dict[str, Any]],
        error: Optional[str],
    ) -> None:
        if seq != self._search_seq:
            return
        sort_name = "Most Downloaded GGUF" if self._sort_mode == "downloads" else "Trending GGUF"
        note = (
            (f"Showing {len(repos)} GGUF repo(s) for '{query}'" if query else sort_name)
            if not error
            else f"[#d29922]Hugging Face unreachable ({error}); showing {len(repos)} match(es)[/]"
        )
        self._render_repos(repos, source_note=note)

    def _render_repos(self, repos: List[Dict[str, Any]], source_note: str) -> None:
        self._repos = repos
        ram_gb = get_system_ram_gb()
        self.query_one("#install-status", Static).update(
            f"System RAM: [b #3fb950]{ram_gb:.1f} GB[/]  ·  {source_note}"
        )
        ol = self.query_one("#modal-list", OptionList)
        ol.clear_options()
        if not repos:
            ol.add_option(Option(Text("  No matching GGUF repositories found.", style="dim"), id="__NONE__", disabled=True))
            return
        for item in repos:
            repo_id = str(item["repo_id"])
            size_mb = int(item.get("size_mb") or 0)
            likes = int(item.get("likes") or 0)
            short_repo = repo_id if len(repo_id) <= 42 else repo_id[:39] + "..."

            row = Text(no_wrap=True, overflow="ellipsis")
            if size_mb > 0 and ram_gb > 0:
                size_gb = size_mb / 1024.0
                if size_gb <= ram_gb * 0.65:
                    row.append(" ● ", style="#3fb950")
                elif size_gb <= ram_gb * 0.88:
                    row.append(" ● ", style="#d29922")
                else:
                    row.append(" ● ", style="#f85149")
            else:
                row.append("   ", style="#6e7681")
            row.append(f"{short_repo:<42} ", style="bold white")
            if size_mb > 0:
                row.append(f"{size_mb:,} MB", style="#8b949e")
            elif likes > 0:
                row.append(f"♥ {likes:,}", style="#8b949e")
            ol.add_option(Option(row, id=repo_id))
        ol.highlighted = 0

    def on_key(self, event) -> None:
        if event.key == "down":
            focused = self.app.focused
            if focused and focused.id == "modal-search":
                ol = self.query_one("#modal-list", OptionList)
                if ol.option_count > 0:
                    ol.focus()
                    event.prevent_default()
                    event.stop()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        repo_id = str(event.option.id or "")
        if not repo_id or repo_id == "__NONE__":
            return
        match = next((r for r in self._repos if r["repo_id"] == repo_id), None)
        label = match.get("label", repo_id) if match else repo_id
        self.app.push_screen(HFRepoFilesModal(repo_id, label), self._on_file_downloaded)

    def _on_file_downloaded(self, dest_path: Optional[str]) -> None:
        if dest_path:
            self.dismiss(dest_path)

    def action_import_local(self) -> None:
        self.dismiss("__IMPORT_LOCAL__")

    def action_close_modal(self) -> None:
        self.dismiss(None)
