"""Consistent-output code generation agent built on LangGraph + LangChain.

Pipeline: plausibility gate -> repo context harvest -> planner -> bounded
codegen worker -> deterministic static gate -> test generation -> sandboxed
test run -> critic (evaluator-optimizer) -> security gate -> finalize.

Every node is traced end-to-end with OpenTelemetry and exported to Arize
Phoenix. Model access goes through a resilient multi-provider router
(Groq / Gemini / Claude / OpenAI / KIMI / GLM / local Qwen2.5-1.5B SLM).
"""

__version__ = "1.0.0"
