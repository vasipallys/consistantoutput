"""Pydantic schemas for every LLM structured output.

"JSON schema everywhere" — no node consumes free-form model text; each LLM
call returns one of these validated objects, which is what makes the pipeline
output consistent run-to-run.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class GateDecision(BaseModel):
    """Plausibility gate: is the requirement actionable as stated?"""

    verdict: Literal["proceed", "clarify", "reject"] = Field(
        description="proceed = actionable; clarify = ambiguous, needs user input; "
                    "reject = not a code-generation request or unsafe")
    reasons: list[str] = Field(default_factory=list)
    clarifying_questions: list[str] = Field(default_factory=list)


class ContextQuery(BaseModel):
    """Keywords/symbols the planner should look for in the existing codebase."""

    keywords: list[str] = Field(default_factory=list,
                                description="identifiers, file names, concepts to search for")


class PlanTask(BaseModel):
    file: str = Field(description="relative path of the file to create or modify")
    action: Literal["create", "modify"] = "create"
    description: str = Field(description="what this file must contain / what changes to make")
    depends_on: list[str] = Field(default_factory=list,
                                  description="files this task depends on")


class Plan(BaseModel):
    summary: str = Field(description="one-paragraph implementation strategy")
    tasks: list[PlanTask]
    risks: list[str] = Field(default_factory=list)


class GeneratedFile(BaseModel):
    path: str
    content: str
    notes: str = ""


class GeneratedTests(BaseModel):
    files: list[GeneratedFile]
    strategy: str = Field(default="", description="what the tests cover and why")


class ReviewResult(BaseModel):
    """Critic output — the evaluator half of the evaluator-optimizer loop."""

    verdict: Literal["approve", "revise"]
    feedback: str = Field(default="", description="specific, actionable revision guidance")
    scores: dict[str, int] = Field(
        default_factory=dict,
        description="1-5 rubric scores: correctness, completeness, style_fit, safety")


class SecurityResult(BaseModel):
    verdict: Literal["pass", "block"]
    findings: list[str] = Field(default_factory=list)
