"""Critic — the evaluator half of the evaluator-optimizer loop.

Generator-critic split (Critic pattern): the review runs on a different model
chain than the coder, scoring against an explicit rubric. Its verdict drives
the bounded revision loop in the graph.
"""

from __future__ import annotations

from ..llm import llm_for_role
from ..observability import node_span
from ..schemas import ReviewResult
from ..state import CodegenState

_PROMPT = """You are a strict senior code reviewer. Review the generated code \
against the requirement and the existing codebase conventions.

Requirement:
{requirement}

Existing codebase context:
{context}

Generated files:
{files}

Test results:
{test_report}

Rubric (score each 1-5): correctness, completeness, style_fit (matches the \
existing codebase), safety.

Verdict rules:
- "approve" only if the code fully implements the requirement, tests pass, \
and every rubric score is 4 or 5.
- Otherwise "revise", with specific, file-level, actionable feedback — the \
next pass will follow it literally."""


def reviewer(state: CodegenState) -> dict:
    files_block = "\n".join(
        f"### {path}\n```\n{content[:6000]}\n```"
        for path, content in state["generated_files"].items()
    )
    with node_span("reviewer", revision=state.get("revision_count", 0)) as span:
        result = llm_for_role("critic").invoke_structured(
            _PROMPT.format(
                requirement=state["requirement"],
                context=state["context_pack"][:20000],
                files=files_block,
                test_report=state.get("test_report", "(not run)"),
            ),
            ReviewResult,
        )
        span.set_attribute("codegen.review.verdict", result.verdict)
        for name, score in result.scores.items():
            span.set_attribute(f"codegen.review.score.{name}", score)
        update: dict = {
            "review_verdict": result.verdict,
            "review_feedback": result.feedback,
        }
        if result.verdict == "revise":
            update["revision_count"] = state.get("revision_count", 0) + 1
        return update
