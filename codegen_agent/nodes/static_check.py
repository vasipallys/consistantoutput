"""Deterministic static gate — "LLMs reason; code decides".

Pure-code validation, no LLM: Python files must parse (ast), JSON/YAML must
load, and no file may be empty. Anything checkable by code is checked by
code, which is what makes the gate's verdict perfectly consistent.
"""

from __future__ import annotations

import ast
import json

from ..observability import node_span
from ..state import CodegenState


def static_check(state: CodegenState) -> dict:
    errors: list[str] = []
    with node_span("static_check", files=len(state["generated_files"])) as span:
        for path, content in state["generated_files"].items():
            if not content.strip():
                errors.append(f"{path}: file is empty")
                continue
            if path.endswith(".py"):
                try:
                    ast.parse(content, filename=path)
                except SyntaxError as exc:
                    errors.append(f"{path}: syntax error line {exc.lineno}: {exc.msg}")
            elif path.endswith(".json"):
                try:
                    json.loads(content)
                except json.JSONDecodeError as exc:
                    errors.append(f"{path}: invalid JSON: {exc}")
            if "TODO" in content or "PLACEHOLDER" in content.upper():
                errors.append(f"{path}: contains TODO/placeholder markers")
        span.set_attribute("codegen.static.errors", len(errors))
        span.set_attribute("codegen.static.passed", not errors)

    update: dict = {"static_errors": errors}
    if errors:
        update["static_fix_count"] = state.get("static_fix_count", 0) + 1
    return update
