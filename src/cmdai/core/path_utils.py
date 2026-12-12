"""Small, dependency-free helpers for path separators.

The application runs on Windows and on POSIX systems. A path that arrives from
the model, a saved session or a user typing in the TUI may use either separator
style. ``os.path`` only understands the style of the host system, so a Windows
path such as ``src\\app.py`` is one file name on Linux (and vice versa).

Everything here is deliberately limited to separators: no drive-letter mapping,
no filesystem access. Resolving and sandboxing paths stays in the caller.
"""

from __future__ import annotations

import os
from typing import Any, Optional


def normalize_separators(value: Any, sep: Optional[str] = None) -> str:
    """Return *value* with both slash styles converted to the host separator.

    ``/`` and ``\\`` are accepted on every platform, so the same call works for
    a Windows path on Linux and a POSIX path on Windows. Surrounding quotes are
    removed because paths copied from chats often carry them.
    """
    text = str(value or "").strip()
    if not text:
        return text

    if len(text) >= 2 and (
        (text[0] == '"' and text[-1] == '"')
        or (text[0] == "'" and text[-1] == "'")
    ):
        text = text[1:-1].strip()
    if not text:
        return text

    target = sep or os.sep
    if target == "/":
        return text.replace("\\", "/")
    return text.replace("/", "\\")


def to_posix(value: Any) -> str:
    """Return *value* with POSIX separators, regardless of the host system."""
    return normalize_separators(value, sep="/")


def display_path(value: Any) -> str:
    """Return *value* with the separator native to the current system.

    Used for text shown to the user: ``src/app.py`` on Linux and
    ``src\\app.py`` on Windows.
    """
    return normalize_separators(value)


def is_within(root: str, candidate: str) -> bool:
    """Return True when *candidate* resolves inside *root*.

    Symlinks are resolved on both sides. A missing candidate is fine: the
    comparison is lexical once symlinks in the existing prefix are resolved.
    """
    root_real = os.path.realpath(root or ".")
    cand_real = os.path.realpath(candidate or ".")
    try:
        common = os.path.commonpath([root_real, cand_real])
    except ValueError:
        # Different drives on Windows.
        return False
    return os.path.normcase(common) == os.path.normcase(root_real)
