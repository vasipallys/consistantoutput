"""CLI entry point.

Usage:
    python -m codegen_agent.cli --requirement "Add a REST endpoint ..." \
        --workspace path/to/repo

    python -m codegen_agent.cli --requirement-file req.md --workspace . \
        --thread my-run-1          # resume-safe: rerun with same thread id

Tracing starts before the first LLM call so the full run — every node, every
model call, every retry — lands in one Phoenix trace.
"""

from __future__ import annotations

import argparse
import logging
import sys
import uuid
from pathlib import Path

from rich.console import Console
from rich.markdown import Markdown

from .graph import build_checkpointed_graph
from .observability import init_tracing, node_span

console = Console()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="codegen-agent",
        description="Context-aware, multi-LLM code generation pipeline "
                    "(LangGraph + Phoenix observability)")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--requirement", help="requirement text")
    group.add_argument("--requirement-file", help="path to a file with the requirement")
    parser.add_argument("--workspace", default=".",
                        help="target repository the code must fit into (default: cwd)")
    parser.add_argument("--thread", default=None,
                        help="thread id for resume-safe checkpointing (default: random)")
    parser.add_argument("--checkpoint-db", default="codegen_checkpoints.sqlite")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )

    requirement = args.requirement or Path(args.requirement_file).read_text(encoding="utf-8")
    thread_id = args.thread or f"codegen-{uuid.uuid4().hex[:8]}"

    init_tracing()
    graph = build_checkpointed_graph(args.checkpoint_db)
    config = {"configurable": {"thread_id": thread_id}, "recursion_limit": 60}

    console.rule("[bold]codegen-agent")
    console.print(f"thread    : {thread_id}")
    console.print(f"workspace : {Path(args.workspace).resolve()}")

    with node_span("pipeline", thread_id=thread_id):
        final_state = None
        for event in graph.stream(
            {"requirement": requirement, "workspace_dir": args.workspace,
             "revision_count": 0, "static_fix_count": 0},
            config=config,
            stream_mode="values",
        ):
            final_state = event
            done = [k for k in ("gate_verdict", "plan_summary", "static_errors",
                                "test_report", "review_verdict", "security_verdict",
                                "status") if event.get(k) not in (None, "", [])]
            if done:
                console.print(f"[dim]progress: {', '.join(done)}[/dim]")

    if final_state is None:
        console.print("[red]No output produced.[/red]")
        return 2

    console.rule("[bold]report")
    console.print(Markdown(final_state.get("final_report", "(no report)")))
    status = final_state.get("status", "")
    return 0 if status == "success" else 1


if __name__ == "__main__":
    sys.exit(main())
