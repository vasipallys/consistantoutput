"""Bounded codegen worker — the optimizer half of the evaluator-optimizer loop.

Tasks execute sequentially in plan order (not parallel fan-out) so each file
is generated with visibility of files already produced in this run — the key
to internally consistent output. On revision passes, critic feedback, static
errors, and test failures are injected into the prompt.
"""

from __future__ import annotations

from ..llm import llm_for_role
from ..observability import node_span
from ..schemas import GeneratedFile
from ..state import CodegenState

_GEN_PROMPT = """You are an expert software engineer. Generate the complete \
content of ONE file as part of an implementation plan.

Requirement:
{requirement}

Plan summary: {plan_summary}

Your task:
- File: {file}
- Action: {action}
- Description: {description}

Existing codebase context (match its conventions exactly):
{context}

Files already generated in this run (stay consistent with them):
{generated}
{feedback_block}
Rules:
- Output the FULL file content, production quality, no placeholders or TODOs.
- Match the existing codebase's style, imports, and structure.
- The file must be internally complete and consistent with the other files."""

_FEEDBACK_TEMPLATE = """
Previous attempt had problems that MUST be fixed in this revision:
{items}
"""


def codegen(state: CodegenState) -> dict:
    llm = llm_for_role("coder")
    generated: dict[str, str] = dict(state.get("generated_files") or {})
    feedback_items: list[str] = []
    if state.get("static_errors"):
        feedback_items += [f"Static check error: {e}" for e in state["static_errors"]]
    if state.get("test_report") and not state.get("tests_passed", True):
        feedback_items.append(f"Failing tests:\n{state['test_report'][:4000]}")
    if state.get("review_verdict") == "revise":
        feedback_items.append(f"Reviewer feedback:\n{state['review_feedback']}")
    feedback_block = (
        _FEEDBACK_TEMPLATE.format(items="\n".join(f"- {i}" for i in feedback_items))
        if feedback_items else ""
    )

    with node_span("codegen",
                   tasks=len(state["plan"]),
                   revision=state.get("revision_count", 0),
                   has_feedback=bool(feedback_items)) as span:
        for task in state["plan"]:
            with node_span("codegen.task", file=task["file"], action=task["action"]):
                result = llm.invoke_structured(
                    _GEN_PROMPT.format(
                        requirement=state["requirement"],
                        plan_summary=state.get("plan_summary", ""),
                        file=task["file"],
                        action=task["action"],
                        description=task["description"],
                        context=state["context_pack"],
                        generated=_summarize(generated),
                        feedback_block=feedback_block,
                    ),
                    GeneratedFile,
                )
                # The plan, not the model, decides the path (determinism boundary).
                generated[task["file"]] = result.content
        span.set_attribute("codegen.files_generated", len(generated))

    return {
        "generated_files": generated,
        # Reset downstream verdicts; they must be re-earned after regeneration.
        "static_errors": [],
        "tests_passed": False,
        "review_verdict": "",
    }


def _summarize(generated: dict[str, str]) -> str:
    if not generated:
        return "(none yet)"
    parts = []
    for path, content in generated.items():
        body = content if len(content) <= 6000 else content[:6000] + "\n... (truncated)"
        parts.append(f"### {path}\n```\n{body}\n```")
    return "\n".join(parts)
