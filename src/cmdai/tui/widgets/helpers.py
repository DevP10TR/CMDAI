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

def get_lexer_for_path(path: str) -> str:
    """Return Pygments lexer name based on file extension."""
    if not path:
        return "text"
    import os
    clean_p = path.split(" (")[0].strip()
    ext = os.path.splitext(clean_p)[1].lower().lstrip(".")
    ext_map = {
        "html": "html", "htm": "html",
        "py": "python", "pyw": "python",
        "js": "javascript", "jsx": "javascript", "mjs": "javascript", "cjs": "javascript",
        "ts": "typescript", "tsx": "typescript",
        "css": "css", "scss": "scss", "sass": "sass", "less": "less",
        "json": "json", "yaml": "yaml", "yml": "yaml", "toml": "toml",
        "md": "markdown", "markdown": "markdown",
        "sh": "bash", "bash": "bash", "zsh": "bash", "ps1": "powershell", "bat": "batch", "cmd": "batch",
        "rs": "rust", "go": "go", "cpp": "cpp", "c": "c", "h": "c", "hpp": "cpp",
        "java": "java", "kt": "kotlin", "cs": "csharp", "php": "php", "sql": "sql",
        "xml": "xml", "svg": "xml",
    }
    return ext_map.get(ext, ext or "text")


def is_api_error_message(text: str) -> bool:
    t = str(text or "").strip()
    if not t:
        return False
    tl = t.lower()
    if "<tool:" in tl or "```" in tl:
        return False
    if tl.startswith(("⚠ api error", "opencode bridge:", "api error", "error:", "model error:", "provider error:", "**error", "**model connection error", "execution error", "connection error")):
        return True
    if len(tl) <= 600 and tl.count("\n") <= 4 and any(k in tl for k in (
        "free usage limit reached",
        "upstream model is overloaded",
        "rate limit reached",
        "quota exceeded",
        "resource exhausted",
        "[http 401]",
        "[http 403]",
        "[http 429]",
        "[http 500]",
        "[http 502]",
        "[http 503]",
        "[http 504]",
    )):
        return True
    return False


def classify_step_api_error(text: str) -> tuple[bool, bool]:
    """Return ``(is_api_err, is_vision_err)`` for a completed step output.

    Avoids false positives on valid model responses (e.g. HTML/CSS/JS inside
    ``<tool:write>`` or fenced code blocks containing ``image`` + ``400``/``invalid``).
    """
    s_low = str(text or "").lower().strip()
    if not s_low:
        return (False, False)
    if "<tool:" in s_low or "```" in s_low:
        return (False, False)

    err_prefixes = (
        "⚠ api error",
        "api error",
        "⚠ opencode local error",
        "opencode local error",
        "connection error:",
        "opencode bridge:",
        "[http 4",
        "[http 5",
    )
    has_err_prefix = s_low.startswith(err_prefixes)

    is_short_err_banner = False
    if not has_err_prefix and len(s_low) <= 600 and s_low.count("\n") <= 4:
        is_short_err_banner = bool(
            "opencode bridge" in s_low
            or "[http 5" in s_low
            or "[http 4" in s_low
            or "free usage limit reached" in s_low
            or "usage limit reached" in s_low
            or "api key required" in s_low
            or ("unauthorized" in s_low and ("401" in s_low or "api" in s_low or "key" in s_low))
            or ("rate limit" in s_low and ("429" in s_low or "exceeded" in s_low or "reached" in s_low))
            or "insufficient_quota" in s_low
            or "quota exceeded" in s_low
            or ("model not found" in s_low and "error" in s_low)
            or ("503" in s_low and "service" in s_low)
        )

    is_api_err = bool(has_err_prefix or is_short_err_banner)
    is_vision_err = bool(
        is_api_err
        and any(k in s_low for k in ("image", "vision", "multimodal"))
        and any(k in s_low for k in ("400", "422", "unsupported", "not support", "invalid", "content type"))
    )
    return (is_api_err, is_vision_err)


def copy_text_to_clipboard(text: str) -> bool:
    """Copies text to clipboard safely using Win32 API (fast), pyperclip, or clip.exe."""
    if not text:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            CF_UNICODETEXT = 13
            GMEM_MOVEABLE = 0x0002
            u32 = ctypes.windll.user32
            k32 = ctypes.windll.kernel32
            k32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
            k32.GlobalAlloc.restype = wintypes.HGLOBAL
            k32.GlobalLock.argtypes = [wintypes.HGLOBAL]
            k32.GlobalLock.restype = wintypes.LPVOID
            k32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
            u32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]

            data = text.encode("utf-16-le") + b"\x00\x00"
            if u32.OpenClipboard(None):
                try:
                    u32.EmptyClipboard()
                    h_mem = k32.GlobalAlloc(GMEM_MOVEABLE, len(data))
                    if h_mem:
                        ptr = k32.GlobalLock(h_mem)
                        if ptr:
                            ctypes.memmove(ptr, data, len(data))
                            k32.GlobalUnlock(h_mem)
                            u32.SetClipboardData(CF_UNICODETEXT, h_mem)
                            return True
                finally:
                    u32.CloseClipboard()
        except Exception:
            pass
    try:
        import pyperclip
        pyperclip.copy(text)
        return True
    except Exception:
        pass
    try:
        import subprocess
        cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        p = subprocess.Popen(["clip"], stdin=subprocess.PIPE, shell=True, creationflags=cflags)
        p.communicate(input=text.encode("utf-16le"), timeout=2.0)
        return True
    except Exception:
        pass
    return False


def subprocess_run_copy(text: str) -> None:
    copy_text_to_clipboard(text)


def build_diff_text_from_details(details: Dict[str, Any]) -> str:
    """Builds clean unified diff text for a proposed tool action."""
    action = details.get("action", "edit")
    target = details.get("path") or details.get("cmd") or "action"
    old = details.get("old", "")
    new = details.get("new", "")
    content = details.get("content", "")

    if action == "edit" and (old or new):
        old_lines = old.splitlines(keepends=True)
        new_lines = new.splitlines(keepends=True)
        diff = list(difflib.unified_diff(
            old_lines, new_lines,
            fromfile=f"a/{target}",
            tofile=f"b/{target}",
        ))
        return "".join(diff) if diff else "(No content differences)"
    elif action == "write" and content:
        lines = content.splitlines()[:150]
        preview = "".join([f"+{line}\n" for line in lines])
        if len(content.splitlines()) > 150:
            preview += f"... [{len(content.splitlines()) - 150} lines truncated]\n"
        return f"--- /dev/null\n+++ b/{target}\n" + preview
    elif action == "command":
        cmd = details.get("cmd") or target
        return f"$ {cmd}\n\n# Terminal shell command execution requested by agent.\n# Press Allow (y) to run or Reject (n) to skip."
    return "(Preview unavailable)"


INTERNAL_NUDGE_PREFIXES = (
    "Kontynuuj na podstawie",
    "Nie zatrzymuj się na samej",
    "Wywołaj teraz subagenta",
    "oraz przedstawić zwięzłe",
    "Zakończyłeś fazę myślenia",
    "Narzędzia zostały już wykonane",
    "W trybie PLAN musisz",
    "PLAN MODE ACTIVE:",
    "<plan>",
    "[PLAN REVIEW DUE",
)


def is_internal_nudge_text(text: str) -> bool:
    """Return True for internal worker nudges that should not appear as user timeline turns."""
    s = str(text or "").lstrip()
    return any(s.startswith(p) for p in INTERNAL_NUDGE_PREFIXES)
