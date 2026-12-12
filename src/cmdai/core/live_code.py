"""Helpers for decoding a tool call's code argument while it streams.

Providers send native tool arguments as a JSON string, often one token at a
time.  During streaming that string is incomplete and may end in the middle of
an escape sequence, so ``json.loads`` cannot be used.  The helpers here decode
the string fragment (including ``\\n``, ``\\t``, ``\\"`` and ``\\\\``) without
requiring a closing quote, which is what the live Write preview needs.
"""

from typing import Optional

__all__ = [
    "canonical_tool_name",
    "decode_json_string_fragment",
    "extract_code_from_tool_args",
]


_TOOL_ALIASES = {
    "create_file": "write",
    "write_file": "write",
    "write_to_file": "write",
    "save_file": "write",
    "replace_file_content": "edit",
    "edit_file": "edit",
    "patch_file": "edit",
    "apply_patch": "edit",
    "multi_edit": "edit",
    "read_file": "read",
    "view_file": "read",
}


def canonical_tool_name(name: str) -> str:
    """Map provider-specific tool names onto the internal ones."""
    key = str(name or "").strip()
    return _TOOL_ALIASES.get(key.lower(), key)



_ESCAPE_MAP = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
}

# Keys under which providers put the file body.  Keep this list to code-ish
# keys so a native ``text``/``query`` argument (search, web) is not mistaken
# for file content.
_CODE_KEYS = (
    "CodeContent",
    "code_content",
    "content",
    "contents",
    "code",
    "new",
    "new_content",
    "new_str",
    "new_string",
    "file_content",
    "replacementContent",
    "replacement_content",
)

_KEY_RE = None
_PATH_RE = None


def _path_re():
    global _PATH_RE
    if _PATH_RE is None:
        import re

        _PATH_RE = re.compile(
            r'"(?:path|file|filePath|filepath|file_path|filename|file_name|'
            r'dest|destination|target|target_file|TargetFile|absolutePath|'
            r'absolutepath|absolute_path|output_file|outputFile|save_path)"\s*:',
            re.IGNORECASE,
        )
    return _PATH_RE


def _key_re():
    global _KEY_RE
    if _KEY_RE is None:
        import re

        joined = "|".join(_CODE_KEYS)
        _KEY_RE = re.compile(
            r'"(?:' + joined + r')"\s*:\s*"',
            re.IGNORECASE,
        )
    return _KEY_RE


def decode_json_string_fragment(text: str) -> str:
    """Decode the escapes in a (possibly truncated) JSON string body.

    Unlike ``json.loads`` this accepts an unterminated string, which is the
    normal state while tool arguments are still streaming.  A trailing lone
    backslash is dropped because it is the start of an escape that has not
    arrived yet.
    """
    raw = str(text or "")
    out = []
    i = 0
    length = len(raw)
    while i < length:
        ch = raw[i]
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        if i + 1 >= length:
            # Escape sequence split across chunks; wait for the rest.
            break
        nxt = raw[i + 1]
        if nxt == "u":
            if i + 5 < length:
                try:
                    out.append(chr(int(raw[i + 2 : i + 6], 16)))
                    i += 6
                    continue
                except ValueError:
                    pass
            # Incomplete \\uXXXX while streaming.
            break
        out.append(_ESCAPE_MAP.get(nxt, nxt))
        i += 2
    return "".join(out)


def _take_string_tail(raw: str, start: int) -> str:
    """Return the raw (still escaped) string body starting at ``start``.

    Stops at the first unescaped closing quote.  If the string is unfinished
    the whole remainder is returned.
    """
    out = []
    i = start
    length = len(raw)
    while i < length:
        ch = raw[i]
        if ch == "\\":
            if i + 1 < length:
                out.append(ch)
                out.append(raw[i + 1])
                i += 2
                continue
            break
        if ch == '"':
            break
        out.append(ch)
        i += 1
    return "".join(out)


def extract_code_from_tool_args(raw: str) -> Optional[str]:
    """Extract and decode a code body from native JSON tool arguments.

    Returns ``None`` when ``raw`` is not JSON or does not contain a code key
    yet, so callers can fall back to the raw arguments / a placeholder.
    """
    text = str(raw or "")
    stripped = text.lstrip()
    if not stripped.startswith(("{", "[")):
        return None
    # Only treat this as tool arguments when it also carries a target.  A file
    # being written can itself be JSON with a "content" key; re-parsing that
    # would slice the file instead of showing it.
    if not _path_re().search(text):
        return None
    match = _key_re().search(text)
    if not match:
        return None
    return decode_json_string_fragment(_take_string_tail(text, match.end()))
