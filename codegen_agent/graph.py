"""LangGraph pipeline assembly.

Topology (every loop bounded, every gate explicit):

    START
      └─ intake_gate ── clarify/reject ──────────────────────────┐
            │ proceed                                             │
      context_harvest → planner → codegen → static_check          │
                            ▲         │        │                  │
                            │         │   errors & budget left    │
                            │         └────────┘ (bounded fix loop)
                            │                  │ clean / budget out
                            │              testgen → run_tests
                            │                            │
                            │                        reviewer
                            │  revise & budget left      │
                            └────────────────────────────┤
                                          approve / budget out
                                                     security_gate
                                                         │
                                                     finalize → END

Checkpointed with SQLite so a run can resume after a crash or interrupt
(resume-safe session pattern).
"""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from .config import SETTINGS
from .nodes import (
    codegen, context_harvest, finalize, intake_gate, planner, reviewer,
    run_tests, security_gate, static_check, testgen,
)
from .state import CodegenState


# ---------------------------------------------------------------------------
# Conditional routers — pure functions over state; no LLM calls, so routing
# is deterministic and cheap.
# ---------------------------------------------------------------------------

def route_after_gate(state: CodegenState) -> str:
    return "context_harvest" if state["gate_verdict"] == "proceed" else "finalize"


def route_after_static(state: CodegenState) -> str:
    if state["static_errors"] and state.get("static_fix_count", 0) <= SETTINGS.max_static_fixes:
        return "codegen"          # bounded deterministic-fix loop
    return "testgen"


def route_after_review(state: CodegenState) -> str:
    if (state["review_verdict"] == "revise"
            and state.get("revision_count", 0) < SETTINGS.max_revisions):
        return "codegen"          # bounded evaluator-optimizer loop
    return "security_gate"


def route_after_tests(state: CodegenState) -> str:
    # Test failures route through the reviewer so revision feedback merges the
    # failure report with rubric findings in a single optimizer pass.
    return "reviewer"


# ---------------------------------------------------------------------------
# Graph builder
# ---------------------------------------------------------------------------

def build_graph(checkpointer=None):
    g = StateGraph(CodegenState)

    g.add_node("intake_gate", intake_gate)
    g.add_node("context_harvest", context_harvest)
    g.add_node("planner", planner)
    g.add_node("codegen", codegen)
    g.add_node("static_check", static_check)
    g.add_node("testgen", testgen)
    g.add_node("run_tests", run_tests)
    g.add_node("reviewer", reviewer)
    g.add_node("security_gate", security_gate)
    g.add_node("finalize", finalize)

    g.add_edge(START, "intake_gate")
    g.add_conditional_edges("intake_gate", route_after_gate,
                            ["context_harvest", "finalize"])
    g.add_edge("context_harvest", "planner")
    g.add_edge("planner", "codegen")
    g.add_edge("codegen", "static_check")
    g.add_conditional_edges("static_check", route_after_static,
                            ["codegen", "testgen"])
    g.add_edge("testgen", "run_tests")
    g.add_conditional_edges("run_tests", route_after_tests, ["reviewer"])
    g.add_conditional_edges("reviewer", route_after_review,
                            ["codegen", "security_gate"])
    g.add_edge("security_gate", "finalize")
    g.add_edge("finalize", END)

    return g.compile(checkpointer=checkpointer)


def build_checkpointed_graph(db_path: str = "codegen_checkpoints.sqlite"):
    """Graph with a durable SQLite checkpointer for resume-safe runs."""
    import sqlite3

    from langgraph.checkpoint.sqlite import SqliteSaver

    conn = sqlite3.connect(db_path, check_same_thread=False)
    return build_graph(checkpointer=SqliteSaver(conn))
