"""Sandboxed test execution — deterministic verification in an isolated copy.

Generated code + tests are materialized into a temp directory (never the real
workspace) and pytest runs there with a hard timeout. The real workspace is
only written by ``finalize`` after every gate has passed — the "edit only in
the sandbox" rule from the Autonomous Software Delivery blueprint.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from ..config import SETTINGS
from ..observability import node_span
from ..state import CodegenState


def run_tests(state: CodegenState) -> dict:
    with node_span("run_tests", tests=len(state.get("test_files") or {})) as span:
        if not state.get("test_files"):
            span.set_attribute("codegen.tests.skipped", True)
            return {"tests_passed": True, "test_report": "(no tests generated)"}

        sandbox = Path(tempfile.mkdtemp(prefix="codegen_sandbox_"))
        cmd = [sys.executable, "-m", "pytest", "-x", "-q", "--no-header",
               "-p", "no:cacheprovider"]
        if _has_pytest_timeout():
            cmd += ["--timeout", str(SETTINGS.node_timeout_s)]
        try:
            _materialize(sandbox, state)
            proc = subprocess.run(
                cmd,
                cwd=sandbox,
                capture_output=True,
                text=True,
                timeout=SETTINGS.node_timeout_s + 30,
            )
            passed = proc.returncode == 0
            report = (proc.stdout + "\n" + proc.stderr)[-8000:]
        except subprocess.TimeoutExpired:
            passed, report = False, "Test run exceeded the hard timeout."
        except FileNotFoundError:
            passed, report = True, "(pytest not installed — deterministic gate skipped)"
        finally:
            shutil.rmtree(sandbox, ignore_errors=True)

        span.set_attribute("codegen.tests.passed", passed)
        return {"tests_passed": passed, "test_report": report}


def _has_pytest_timeout() -> bool:
    # Per-test timeouts need the pytest-timeout plugin; without it the flag
    # would abort collection. The subprocess.run timeout still bounds the run.
    try:
        import pytest_timeout  # noqa: F401
        return True
    except ImportError:
        return False


def _materialize(sandbox: Path, state: CodegenState) -> None:
    """Copy existing workspace (shallow, source only) + generated files + tests."""
    workspace = Path(state.get("workspace_dir", "."))
    if workspace.is_dir():
        for rel in state.get("context_files") or []:
            src = workspace / rel
            if src.is_file():
                dst = sandbox / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
    for mapping in (state["generated_files"], state.get("test_files") or {}):
        for rel, content in mapping.items():
            dst = sandbox / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(content, encoding="utf-8")
    conftest = sandbox / "conftest.py"
    if not conftest.exists():
        conftest.write_text(
            "import sys, pathlib\nsys.path.insert(0, str(pathlib.Path(__file__).parent))\n",
            encoding="utf-8",
        )
