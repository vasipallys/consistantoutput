"""Security gate — Guardrail pattern, two layers.

Layer 1 is deterministic (code, not prompts): pattern scan for hardcoded
secrets and obviously dangerous constructs. Layer 2 is an LLM security review
for issues patterns cannot catch (injection paths, unsafe deserialization in
context). Either layer can block; deterministic findings cannot be talked
around by a model — fail-closed, per the source docs' governance rules.
"""

from __future__ import annotations

import re

from ..llm import llm_for_role
from ..observability import node_span
from ..schemas import SecurityResult
from ..state import CodegenState

_DETERMINISTIC_RULES: list[tuple[str, str]] = [
    (r"(?i)(api[_-]?key|secret|password|token)\s*=\s*['\"][A-Za-z0-9+/_\-]{16,}['\"]",
     "hardcoded credential"),
    (r"\beval\s*\(", "use of eval()"),
    (r"\bexec\s*\(", "use of exec()"),
    (r"pickle\.loads?\s*\(", "unsafe pickle deserialization"),
    (r"subprocess\.[a-z_]+\([^)]*shell\s*=\s*True", "subprocess with shell=True"),
    (r"verify\s*=\s*False", "TLS verification disabled"),
]

_PROMPT = """You are a security reviewer. Scan the generated code for real, \
exploitable security issues: injection, path traversal, unsafe deserialization, \
secrets handling, unsafe defaults. Only report concrete findings — no \
speculative hardening advice.

Verdict "block" only for issues that must not ship; otherwise "pass" \
(findings may still be listed as advisories).

Generated files:
{files}"""


def security_gate(state: CodegenState) -> dict:
    findings: list[str] = []
    with node_span("security_gate") as span:
        # Layer 1: deterministic scan (fail-closed, cannot be prompt-injected)
        for path, content in state["generated_files"].items():
            for pattern, label in _DETERMINISTIC_RULES:
                if re.search(pattern, content):
                    findings.append(f"{path}: {label}")

        deterministic_block = bool(findings)

        # Layer 2: LLM review for context-dependent issues
        llm_verdict = "pass"
        try:
            files_block = "\n".join(
                f"### {p}\n```\n{c[:6000]}\n```"
                for p, c in state["generated_files"].items()
            )
            result = llm_for_role("critic").invoke_structured(
                _PROMPT.format(files=files_block), SecurityResult)
            llm_verdict = result.verdict
            findings.extend(result.findings)
        except Exception as exc:
            # LLM layer degrading must not skip the gate silently
            findings.append(f"(security LLM review unavailable: {exc})")

        verdict = "block" if (deterministic_block or llm_verdict == "block") else "pass"
        span.set_attribute("codegen.security.verdict", verdict)
        span.set_attribute("codegen.security.findings", len(findings))
        return {"security_verdict": verdict, "security_findings": findings}
