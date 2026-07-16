"""Test generation — the Verification pattern.

A separate LLM pass (critic chain, not the coder chain, to avoid the
generator grading its own work) writes pytest tests against the requirement
and the generated code.
"""

from __future__ import annotations

from ..llm import llm_for_role
from ..observability import node_span
from ..schemas import GeneratedTests
from ..state import CodegenState

_PROMPT = """You are a test engineer. Write pytest tests that verify the \
generated code satisfies the requirement. Test observable behavior, not \
implementation details.

Requirement:
{requirement}

Generated files:
{files}

Rules:
- Test file paths must start with "tests/" and file names with "test_".
- Import the code under test using its real module paths as generated above.
- Tests must be runnable with plain `pytest` — no network, no external services.
- Cover the core behaviors of the requirement plus at least one edge case.
- If some code is untestable without external services, mock at the boundary."""


def testgen(state: CodegenState) -> dict:
    files_block = "\n".join(
        f"### {path}\n```\n{content[:6000]}\n```"
        for path, content in state["generated_files"].items()
    )
    with node_span("testgen") as span:
        result = llm_for_role("critic").invoke_structured(
            _PROMPT.format(requirement=state["requirement"], files=files_block),
            GeneratedTests,
        )
        tests = {
            f.path if f.path.startswith("tests/") else f"tests/{f.path.lstrip('/')}":
                f.content
            for f in result.files
        }
        span.set_attribute("codegen.tests.files", len(tests))
        return {"test_files": tests}
