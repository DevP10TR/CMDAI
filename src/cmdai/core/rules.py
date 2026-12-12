"""Optional path-conditional project rules loaded from `.cmdaicode/rules/*.md`."""

from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional


_FRONTMATTER_RE = re.compile(r"^\s*---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|$)", re.DOTALL)
_PATH_TOKEN_RE = re.compile(r"[A-Za-z0-9_.\-/\\]+/[A-Za-z0-9_.\-/\\]*|[A-Za-z0-9_.-]+\.[A-Za-z0-9]{1,8}")


def _normalize_rel_path(p: str, workdir: str = "") -> str:
    s = str(p or "").strip().strip("\"'`")
    if not s:
        return ""
    if workdir and os.path.isabs(s):
        try:
            s = os.path.relpath(s, workdir)
        except Exception:
            pass
    s = s.replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s


def parse_rule_file(path: Path) -> Dict[str, Any]:
    """Parse a single `.cmdaicode/rules/*.md` file with optional `paths:` YAML frontmatter."""
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return {"name": path.stem, "path": str(path), "paths": [], "body": ""}

    paths: List[str] = []
    body = raw.strip()
    m = _FRONTMATTER_RE.match(raw)
    if m:
        fm = m.group(1)
        body = raw[m.end():].strip()
        in_paths = False
        for line in fm.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            low = stripped.lower()
            if low.startswith("paths:"):
                in_paths = True
                rest = stripped.split(":", 1)[1].strip()
                if rest:
                    # Inline `paths: *.py, src/tui/**` or YAML list `[a, b]`
                    cleaned = rest.strip("[]")
                    for part in cleaned.split(","):
                        pat = part.strip().strip("\"'")
                        if pat:
                            paths.append(pat)
                continue
            if in_paths:
                if stripped.startswith("- "):
                    pat = stripped[2:].strip().strip("\"'")
                    if pat:
                        paths.append(pat)
                elif ":" in stripped:
                    in_paths = False

    return {
        "name": path.stem,
        "path": str(path),
        "paths": paths,
        "body": body,
    }


def _glob_matches(pattern: str, rel_path: str) -> bool:
    pat = _normalize_rel_path(pattern)
    cand = _normalize_rel_path(rel_path)
    if not pat or not cand:
        return False
    if fnmatch.fnmatch(cand.lower(), pat.lower()):
        return True
    # Handle `prefix/**` or `prefix/**/file` when matching basename/root
    if pat.endswith("/**"):
        prefix = pat[:-3].rstrip("/")
        if cand.lower() == prefix.lower() or cand.lower().startswith(prefix.lower() + "/"):
            return True
    if "/" not in pat:
        return fnmatch.fnmatch(os.path.basename(cand).lower(), pat.lower())
    return False


def extract_candidate_paths(
    messages: Optional[Iterable[Dict[str, Any]]] = None,
    extra_paths: Optional[Iterable[str]] = None,
    workdir: str = "",
) -> List[str]:
    """Collect active file paths from explicit edits/pins and recent user messages."""
    out: List[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        norm = _normalize_rel_path(val, workdir)
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)

    for ep in extra_paths or []:
        _add(str(ep))

    msgs = list(messages or [])
    for msg in msgs[-6:]:
        if not isinstance(msg, dict) or msg.get("role") != "user":
            continue
        content = msg.get("content")
        if not isinstance(content, str):
            continue
        for tok in _PATH_TOKEN_RE.findall(content):
            if len(tok) <= 200:
                _add(tok)
    return out


def load_matching_rules(
    workdir: str,
    active_paths: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """Return rules from `.cmdaicode/rules/*.md` matching `active_paths` (fast no-op when absent)."""
    if not workdir:
        return []
    rules_dir = Path(workdir) / ".cmdaicode" / "rules"
    if not rules_dir.is_dir():
        return []
    md_files = sorted(rules_dir.glob("*.md"))
    if not md_files:
        return []

    norm_active = [_normalize_rel_path(p, workdir) for p in (active_paths or []) if _normalize_rel_path(p, workdir)]
    matched: List[Dict[str, Any]] = []
    for p in md_files:
        parsed = parse_rule_file(p)
        if not parsed["body"]:
            continue
        pats = parsed["paths"]
        if not pats:
            matched.append(parsed)
        elif norm_active and any(_glob_matches(pat, cand) for pat in pats for cand in norm_active):
            matched.append(parsed)
    return matched


def format_conditional_rules_prompt(
    workdir: str,
    active_paths: Optional[List[str]] = None,
) -> str:
    """Format matching `.cmdaicode/rules/*.md` blocks for injection into the system prompt."""
    rules = load_matching_rules(workdir, active_paths=active_paths)
    if not rules:
        return ""
    blocks = []
    for r in rules:
        scope = ", ".join(r["paths"]) if r["paths"] else "global"
        blocks.append(f"\n\n### CONDITIONAL RULE (`.cmdaicode/rules/{r['name']}.md` [{scope}]):\n{r['body']}\n")
    return "".join(blocks)
