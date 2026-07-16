"""Grounded repository context — "grounding by construction, not by prompt".

The context pack is built deterministically from the actual workspace: a file
tree, plus the highest-relevance source files ranked by keyword hits against
the requirement. The model can only reason over code that really exists, so
generated code fits the current codebase's structure, naming, and idioms.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from ..config import SETTINGS

logger = logging.getLogger(__name__)

_SOURCE_EXTS = {
    ".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".go", ".rs", ".rb",
    ".toml", ".cfg", ".ini", ".yaml", ".yml", ".json", ".md", ".txt",
}
_SKIP_DIRS = {
    ".git", ".venv", "venv", "node_modules", "__pycache__", ".mypy_cache",
    ".pytest_cache", "dist", "build", ".idea", ".vscode", "eggs",
}
_MAX_FILE_BYTES = 200_000


def build_context_pack(workspace: str, requirement: str,
                       extra_keywords: list[str] | None = None) -> tuple[str, list[str]]:
    """Return (context_pack_text, included_file_paths) for the workspace."""
    root = Path(workspace).resolve()
    if not root.is_dir():
        return f"(workspace '{workspace}' does not exist — greenfield project)", []

    files = _collect_files(root)
    tree = _render_tree(root, files)
    keywords = _keywords(requirement) | {k.lower() for k in (extra_keywords or [])}
    ranked = sorted(files, key=lambda f: -_score(root / f, f, keywords))

    included: list[str] = []
    sections: list[str] = [f"## Repository tree ({root.name})\n{tree}"]
    budget = SETTINGS.max_context_chars - len(sections[0])

    for rel in ranked[: SETTINGS.max_context_files]:
        path = root / rel
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if len(text) > 8000:
            text = text[:8000] + "\n... (truncated)"
        section = f"\n## File: {rel}\n```\n{text}\n```"
        if len(section) > budget:
            break
        sections.append(section)
        budget -= len(section)
        included.append(str(rel))

    logger.info("Context pack: %d files, %d chars", len(included),
                sum(len(s) for s in sections))
    return "\n".join(sections), included


def _collect_files(root: Path) -> list[Path]:
    out: list[Path] = []
    for path in root.rglob("*"):
        if any(part in _SKIP_DIRS for part in path.parts):
            continue
        if path.is_file() and path.suffix.lower() in _SOURCE_EXTS:
            try:
                if path.stat().st_size <= _MAX_FILE_BYTES:
                    out.append(path.relative_to(root))
            except OSError:
                continue
    return out


def _render_tree(root: Path, files: list[Path], limit: int = 200) -> str:
    lines = [str(f).replace("\\", "/") for f in sorted(files)[:limit]]
    if len(files) > limit:
        lines.append(f"... and {len(files) - limit} more files")
    return "\n".join(lines) if lines else "(empty repository)"


def _keywords(requirement: str) -> set[str]:
    words = re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", requirement.lower())
    stop = {"the", "and", "for", "with", "that", "this", "should", "must",
            "will", "have", "from", "into", "using", "create", "add", "make"}
    return {w for w in words if w not in stop}


def _score(path: Path, rel: Path, keywords: set[str]) -> float:
    """Relevance = keyword hits in path (weighted) + hits in content."""
    score = 0.0
    rel_lower = str(rel).lower()
    for kw in keywords:
        if kw in rel_lower:
            score += 10.0
    try:
        content = path.read_text(encoding="utf-8", errors="replace").lower()
    except OSError:
        return score
    for kw in keywords:
        score += min(content.count(kw), 20) * 0.5
    # Prefer entry points and configs that define project conventions
    if rel.name in {"pyproject.toml", "setup.py", "requirements.txt", "package.json",
                    "main.py", "app.py", "README.md"}:
        score += 5.0
    return score
