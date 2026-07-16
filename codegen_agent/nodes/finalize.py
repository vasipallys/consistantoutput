"""Finalize — the only node allowed to touch the real workspace.

Writes generated files + tests into an ``_codegen_output`` staging directory
inside the workspace (never overwrites live code directly — the human applies
the diff), and produces the run report. Irreversible action happens exactly
once, at the end, after every gate has passed — the "human approval for
high-impact writes" rule from the delivery blueprint.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from ..observability import node_span
from ..state import CodegenState


def finalize(state: CodegenState) -> dict:
    with node_span("finalize", status_in=state.get("status", "")) as span:
        blocked = state.get("security_verdict") == "block"
        halted = state.get("gate_verdict") in ("clarify", "reject")

        if halted:
            report = _halt_report(state)
            span.set_attribute("codegen.final.status", "halted")
            return {"status": f"halted:{state['gate_verdict']}", "final_report": report}

        out_dir = None
        if not blocked and state.get("generated_files"):
            out_dir = Path(state.get("workspace_dir", ".")) / "_codegen_output"
            for mapping in (state["generated_files"], state.get("test_files") or {}):
                for rel, content in mapping.items():
                    dst = out_dir / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_text(content, encoding="utf-8")

        status = "blocked:security" if blocked else (
            "success" if state.get("review_verdict") == "approve"
            else "completed:budget_exhausted")
        span.set_attribute("codegen.final.status", status)
        return {"status": status, "final_report": _report(state, status, out_dir)}


def _halt_report(state: CodegenState) -> str:
    lines = [f"# Run halted at plausibility gate: {state['gate_verdict']}", ""]
    lines += [f"- {r}" for r in state.get("gate_reasons", [])]
    return "\n".join(lines)


def _report(state: CodegenState, status: str, out_dir: Path | None) -> str:
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    lines = [
        f"# Code generation report — {ts}",
        f"**Status:** {status}",
        f"**Requirement:** {state['requirement'][:500]}",
        f"**Plan:** {state.get('plan_summary', '')}",
        "",
        "## Files",
    ]
    for path in state.get("generated_files", {}):
        lines.append(f"- {path}")
    for path in state.get("test_files") or {}:
        lines.append(f"- {path} (test)")
    lines += [
        "",
        f"**Tests passed:** {state.get('tests_passed')}",
        f"**Review verdict:** {state.get('review_verdict')} "
        f"(revisions used: {state.get('revision_count', 0)})",
        f"**Security:** {state.get('security_verdict')}",
    ]
    if state.get("security_findings"):
        lines += ["", "## Security findings"]
        lines += [f"- {f}" for f in state["security_findings"]]
    if out_dir:
        lines += ["", f"Output staged in: `{out_dir}` — review the diff, then apply."]
    return "\n".join(lines)
