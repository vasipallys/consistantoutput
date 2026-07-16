"""Typed graph state — the single contract every node reads and writes.

Design rule from the source docs: "make state explicit and keep it raw rather
than prompt-formatted, so nodes can reuse the same data safely."
"""

from __future__ import annotations

from typing import Any, TypedDict


class CodegenState(TypedDict, total=False):
    # -- inputs ---------------------------------------------------------------
    requirement: str            # what to build/change
    workspace_dir: str          # repo the generated code must fit into

    # -- gate -----------------------------------------------------------------
    gate_verdict: str           # "proceed" | "clarify" | "reject"
    gate_reasons: list[str]

    # -- grounded context -------------------------------------------------------
    context_pack: str           # relevance-ranked excerpt of the current code
    context_files: list[str]    # files included in the pack

    # -- plan -------------------------------------------------------------------
    plan: list[dict[str, Any]]  # PlanTask dicts (file, action, description)
    plan_summary: str

    # -- generated code ---------------------------------------------------------
    generated_files: dict[str, str]   # rel path -> content
    codegen_notes: str

    # -- deterministic static gate ------------------------------------------------
    static_errors: list[str]
    static_fix_count: int

    # -- tests ---------------------------------------------------------------
    test_files: dict[str, str]
    test_report: str
    tests_passed: bool

    # -- evaluator-optimizer loop ---------------------------------------------
    review_verdict: str         # "approve" | "revise"
    review_feedback: str
    revision_count: int

    # -- security gate -----------------------------------------------------------
    security_verdict: str       # "pass" | "block"
    security_findings: list[str]

    # -- output -----------------------------------------------------------------
    status: str                 # terminal status of the run
    final_report: str
