# consistantoutput — Context-Aware Code Generation Agent

A **reliable, resilient, consistent** code-generation pipeline built with
**Python + LangGraph + LangChain**, with **end-to-end OpenTelemetry
observability exported to Arize Phoenix**, and **multi-LLM support**
(Groq, Gemini, Claude, OpenAI, KIMI, GLM) plus a **local SLM**
(Qwen2.5-1.5B via LM Studio).

Given a requirement and a target repository, it plans, generates code that
matches the *existing* codebase's conventions, statically validates it, writes
and runs tests in a sandbox, critiques and revises within a bounded loop,
security-scans the result, and stages the output for human review.

> Full node-by-node walkthrough, state contract, routing rules, and Phoenix
> trace layout: [docs/APPLICATION_FLOW.md](docs/APPLICATION_FLOW.md) ·
> rendered diagrams with files and function names: [docs/FLOW_DIAGRAM.md](docs/FLOW_DIAGRAM.md)

## The workflow

```
START
  └─ intake_gate ─── clarify / reject ────────────────────────────┐
        │ proceed                                                 │
  context_harvest ──► planner ──► codegen ──► static_check        │
                          ▲          ▲            │               │
                          │          │  errors (bounded fix loop) │
                          │          └────────────┘               │
                          │                       │ clean         │
                          │                   testgen ► run_tests │
                          │                                 │     │
                          │        revise (bounded)     reviewer  │
                          └─────────────────────────────────┤     │
                                                    approve │     │
                                                    security_gate │
                                                            │     │
                                                        finalize ◄┘
                                                            │
                                                           END
```

### Agent patterns used (and where they came from)

| Stage | Pattern | Source-doc principle |
|---|---|---|
| `intake_gate` | Plausibility Gate | "Fail fast; order cheap to expensive" |
| `context_harvest` | Grounding | "Grounding by construction, not by prompt" — the model only sees code that actually exists |
| `planner` | Planning & Decomposition | Typed, dependency-ordered plan via structured output |
| `codegen` | Bounded Orchestrator-Worker | Sequential per-file generation so later files see earlier ones → internally consistent output |
| `static_check` | Determinism Boundary | "LLMs reason; **code decides**" — AST/JSON validation in pure Python |
| `testgen` + `run_tests` | Verification | Tests written by the *critic* chain, executed with pytest in an isolated sandbox |
| `reviewer` | Evaluator-Optimizer (Generator-Critic split) | Different model chain than the coder; rubric-scored; bounded revision loop |
| `security_gate` | Guardrail (two-layer) | Deterministic secret/danger scan that cannot be prompt-injected + LLM review |
| `finalize` | Human Approval for High-Impact Writes | Output staged in `_codegen_output/`, never written over live code |
| whole graph | Resume-Safe Session | SQLite checkpointer; rerun with the same `--thread` to resume |
| model access | Model Routing per Node | Cheap model for gates, strong models for plan/code/review, local SLM as last resort |

### Reliability & resilience mechanisms

- **Retry with exponential backoff** per provider, then **ordered fallback**
  across providers (`ResilientLLM`).
- **Circuit breaker** per provider (3 failures → 120 s cooldown → half-open probe).
- **Every loop is bounded**: `CODEGEN_MAX_REVISIONS`, `CODEGEN_MAX_STATIC_FIXES`,
  plus a graph-level `recursion_limit`.
- **Structured output everywhere** (Pydantic schemas), with a **JSON-repair
  fallback** so the 1.5B local model works without native tool-calling.
- **Deterministic gates** (AST parse, pytest, regex security scan) whose
  verdicts are identical run-to-run.
- **Temperature 0** on every model; the plan — not the model — decides file paths.
- **Sandboxed execution**: tests run in a temp copy; the real workspace is
  only touched by `finalize`, into a staging directory.
- **Observability never breaks the pipeline**: tracing degrades from Phoenix →
  plain OTLP → no-op.

## Quick start

```bash
python -m venv .venv && .venv\Scripts\activate     # Windows
pip install -r requirements.txt
copy .env.example .env                             # then fill in your API keys
```

Start Phoenix (observability UI) in another terminal:

```bash
pip install arize-phoenix
python -m phoenix.server.main serve                # UI at http://localhost:6006
```

(Optional) Start the local SLM: open **LM Studio**, load
`D:\llmstudio\lmstudio-community\Qwen2.5-1.5B`, and start the local server
(default `http://localhost:1234/v1`).

Run:

```bash
python -m codegen_agent.cli \
  --requirement "Add a thread-safe TokenBucketRateLimiter class with an allow(key) method" \
  --workspace path/to/your/repo
```

Or from a file, with a resumable thread id:

```bash
python -m codegen_agent.cli --requirement-file examples/example_requirement.md \
  --workspace . --thread my-feature-1
```

Open http://localhost:6006 to see the full trace: pipeline → nodes → LLM
calls, with token usage, latency, revision counts, gate verdicts, and which
provider actually served each call.

Generated code + tests land in `<workspace>/_codegen_output/` with a run
report — review the diff, then apply.

## Configuration

Everything is in [.env.example](.env.example). Highlights:

```bash
# Role → fallback chain (any of groq, gemini, claude, openai, kimi, glm, local)
CODEGEN_GATE_CHAIN=groq,local          # cheap+fast for the plausibility gate
CODEGEN_PLANNER_CHAIN=claude,openai,gemini
CODEGEN_CODER_CHAIN=claude,openai,glm,kimi
CODEGEN_CRITIC_CHAIN=openai,claude,gemini   # critic ≠ coder (generator-critic split)

CODEGEN_MAX_REVISIONS=3                # evaluator-optimizer budget
CODEGEN_MAX_STATIC_FIXES=2             # static-error fix budget
```

Providers without credentials are skipped automatically; if none in a chain
are available the local SLM is used, so the pipeline runs fully offline.

| Provider | Integration | Endpoint |
|---|---|---|
| Groq | `langchain-groq` | native |
| Gemini | `langchain-google-genai` | native |
| Claude | `langchain-anthropic` | native |
| OpenAI | `langchain-openai` | native |
| KIMI (Moonshot) | `ChatOpenAI` | `https://api.moonshot.ai/v1` |
| GLM (Zhipu) | `ChatOpenAI` | `https://open.bigmodel.cn/api/paas/v4` |
| Local Qwen2.5-1.5B | `ChatOpenAI` | `http://localhost:1234/v1` (LM Studio) |

## Project layout

```
codegen_agent/
├── config.py                 # provider registry, role routing, budgets
├── state.py                  # typed graph state (the node contract)
├── schemas.py                # Pydantic structured-output schemas
├── graph.py                  # LangGraph topology + bounded routing
├── cli.py                    # entry point
├── llm/
│   ├── providers.py          # 7-provider chat-model factory
│   └── router.py             # retry + fallback + circuit breaker + JSON repair
├── context/
│   └── repo_context.py       # deterministic repo scan & relevance ranking
├── observability/
│   └── tracing.py            # Phoenix/OTel setup + per-node spans
└── nodes/                    # one module per pipeline stage
tests/test_pipeline_units.py  # offline tests for the deterministic core
examples/example_requirement.md
docs/APPLICATION_FLOW.md      # complete flow reference (nodes, state, routing)
RECREATION_SPEC.md            # spec to rebuild this system from scratch
```

## Testing

```bash
python -m pytest tests/ -q
```

The tests are fully offline (no API keys needed) and cover graph wiring,
bounded routing, the static gate, SLM JSON repair, the deterministic security
scanner, and context harvesting.

## Design provenance

The workflow synthesizes the agent-pattern corpus in
`Agentic AI Design Patterns` (120 patterns), `Agentic AI Pipeline Patterns`
(37 patterns / decision ladder), the `KYC agentic orchestration` cross-cutting
rules, and the 2026 `Autonomous Software Delivery Agent` realtime blueprint.
See [RECREATION_SPEC.md](RECREATION_SPEC.md) for the full rationale and a
from-scratch rebuild specification.
