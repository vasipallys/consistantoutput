"""Offline unit tests — no LLM calls, no network.

Covers the deterministic core: graph wiring/routing, the static gate, JSON
repair for SLM output, context harvesting, and the security scanner. These
are the pieces whose consistency the pipeline's guarantees rest on.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from codegen_agent.graph import (
    build_graph, route_after_gate, route_after_review, route_after_static,
)
from codegen_agent.llm.router import _extract_json
from codegen_agent.nodes.security import security_gate
from codegen_agent.nodes.static_check import static_check
from codegen_agent.schemas import GateDecision
from codegen_agent.context.repo_context import build_context_pack


def test_graph_compiles():
    graph = build_graph()
    nodes = set(graph.get_graph().nodes)
    assert {"intake_gate", "context_harvest", "planner", "codegen",
            "static_check", "testgen", "run_tests", "reviewer",
            "security_gate", "finalize"} <= nodes


def test_gate_routing():
    assert route_after_gate({"gate_verdict": "proceed"}) == "context_harvest"
    assert route_after_gate({"gate_verdict": "clarify"}) == "finalize"
    assert route_after_gate({"gate_verdict": "reject"}) == "finalize"


def test_static_routing_is_bounded():
    assert route_after_static({"static_errors": ["x"], "static_fix_count": 1}) == "codegen"
    assert route_after_static({"static_errors": ["x"], "static_fix_count": 99}) == "testgen"
    assert route_after_static({"static_errors": [], "static_fix_count": 0}) == "testgen"


def test_review_routing_is_bounded():
    assert route_after_review({"review_verdict": "revise", "revision_count": 0}) == "codegen"
    assert route_after_review({"review_verdict": "revise", "revision_count": 99}) == "security_gate"
    assert route_after_review({"review_verdict": "approve", "revision_count": 0}) == "security_gate"


def test_static_check_catches_syntax_error():
    state = {"generated_files": {"bad.py": "def broken(:\n    pass"}}
    result = static_check(state)
    assert any("syntax error" in e for e in result["static_errors"])


def test_static_check_passes_valid_python():
    state = {"generated_files": {"ok.py": "def add(a, b):\n    return a + b\n"}}
    assert static_check(state)["static_errors"] == []


def test_json_repair_extracts_from_noisy_slm_output():
    noisy = 'Sure! Here is the JSON:\n```json\n{"verdict": "proceed", "reasons": []}\n``` hope that helps'
    decision = _extract_json(noisy, GateDecision)
    assert decision.verdict == "proceed"


def test_security_gate_blocks_hardcoded_secret(monkeypatch):
    # Disable the LLM layer; the deterministic layer must block alone.
    import codegen_agent.nodes.security as sec
    monkeypatch.setattr(sec, "llm_for_role",
                        lambda role: (_ for _ in ()).throw(RuntimeError("offline")))
    state = {"generated_files": {"cfg.py": 'API_KEY = "sk_live_abcdef1234567890XYZ"'}}
    result = security_gate(state)
    assert result["security_verdict"] == "block"


def test_run_tests_sandbox_executes_generated_tests():
    from codegen_agent.nodes.test_runner import run_tests
    state = {
        "workspace_dir": "nonexistent_workspace",
        "context_files": [],
        "generated_files": {"calc.py": "def add(a, b):\n    return a + b\n"},
        "test_files": {
            "tests/test_calc.py":
                "from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n"
        },
    }
    result = run_tests(state)
    assert result["tests_passed"] is True, result["test_report"]


def test_run_tests_reports_failure():
    from codegen_agent.nodes.test_runner import run_tests
    state = {
        "workspace_dir": "nonexistent_workspace",
        "context_files": [],
        "generated_files": {"calc.py": "def add(a, b):\n    return a - b\n"},
        "test_files": {
            "tests/test_calc.py":
                "from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n"
        },
    }
    result = run_tests(state)
    assert result["tests_passed"] is False


def test_context_pack_greenfield(tmp_path):
    pack, files = build_context_pack(str(tmp_path / "missing"), "build an api")
    assert "greenfield" in pack
    assert files == []


def test_context_pack_ranks_relevant_files(tmp_path):
    (tmp_path / "billing.py").write_text("def charge_invoice(): pass", encoding="utf-8")
    (tmp_path / "unrelated.py").write_text("x = 1", encoding="utf-8")
    pack, files = build_context_pack(str(tmp_path), "add invoice billing discount")
    assert "billing.py" in pack
    assert "billing.py" in files[0]
