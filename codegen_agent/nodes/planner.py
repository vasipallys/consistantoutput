"""Context harvest + planner.

``context_harvest`` grounds the run in the current codebase (deterministic
scan + LLM-suggested search keywords). ``planner`` produces a typed,
dependency-ordered task plan — the Planning & Decomposition pattern with a
structured-output contract so downstream nodes never parse prose.
"""

from __future__ import annotations

from ..context import build_context_pack
from ..llm import llm_for_role
from ..observability import node_span
from ..schemas import ContextQuery, Plan
from ..state import CodegenState

_KEYWORD_PROMPT = """Extract search keywords for finding code relevant to this \
requirement in an existing repository. Include likely file names, class/function \
identifiers, and domain concepts.

Requirement:
{requirement}"""

_PLAN_PROMPT = """You are a senior software architect. Produce an implementation \
plan for the requirement below, fitting the EXISTING codebase context exactly — \
reuse its structure, naming conventions, frameworks, and idioms. Do not invent \
files or APIs that conflict with what exists.

Requirement:
{requirement}

Current codebase context:
{context}

Rules:
- Each task = one file to create or modify, with a precise description.
- Order tasks so dependencies come first (depends_on lists prerequisite files).
- Prefer modifying existing files over creating parallel new ones.
- Keep the plan minimal: only files strictly needed for the requirement.
- List concrete risks (breaking changes, missing information, assumptions made)."""


def context_harvest(state: CodegenState) -> dict:
    with node_span("context_harvest", workspace=state.get("workspace_dir")) as span:
        keywords: list[str] = []
        try:
            query = llm_for_role("gate").invoke_structured(
                _KEYWORD_PROMPT.format(requirement=state["requirement"]),
                ContextQuery,
            )
            keywords = query.keywords
        except Exception:
            pass  # deterministic keyword extraction still applies
        pack, files = build_context_pack(
            state.get("workspace_dir", "."), state["requirement"], keywords)
        span.set_attribute("codegen.context.files", len(files))
        span.set_attribute("codegen.context.chars", len(pack))
        return {"context_pack": pack, "context_files": files}


def planner(state: CodegenState) -> dict:
    with node_span("planner") as span:
        plan = llm_for_role("planner").invoke_structured(
            _PLAN_PROMPT.format(
                requirement=state["requirement"],
                context=state["context_pack"],
            ),
            Plan,
        )
        span.set_attribute("codegen.plan.tasks", len(plan.tasks))
        return {
            "plan": [t.model_dump() for t in plan.tasks],
            "plan_summary": plan.summary,
        }
