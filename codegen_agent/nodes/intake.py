"""Plausibility gate — cheapest node runs first ("order cheap to expensive").

A fast model (Groq / local SLM) decides whether the requirement is actionable
before any expensive planning or generation happens. Ambiguous requirements
fail fast with clarifying questions instead of producing inconsistent code.
"""

from __future__ import annotations

from ..llm import llm_for_role
from ..observability import node_span
from ..schemas import GateDecision
from ..state import CodegenState

_PROMPT = """You are a requirements gate for a code-generation pipeline.
Assess whether this requirement is actionable enough to implement reliably.

Requirement:
{requirement}

Target workspace: {workspace}

Verdicts:
- "proceed": specific enough to plan and implement (imperfect is fine; \
reasonable defaults may be assumed).
- "clarify": critically ambiguous — a wrong guess would waste the whole run. \
Provide clarifying_questions.
- "reject": not a software code-generation request, or asks for malicious code.

Be permissive: only use "clarify" when implementation is impossible without \
the answer."""


def intake_gate(state: CodegenState) -> dict:
    with node_span("intake_gate", requirement_len=len(state["requirement"])) as span:
        decision = llm_for_role("gate").invoke_structured(
            _PROMPT.format(
                requirement=state["requirement"],
                workspace=state.get("workspace_dir", "(new project)"),
            ),
            GateDecision,
        )
        span.set_attribute("codegen.gate.verdict", decision.verdict)
        reasons = decision.reasons + decision.clarifying_questions
        return {"gate_verdict": decision.verdict, "gate_reasons": reasons}
