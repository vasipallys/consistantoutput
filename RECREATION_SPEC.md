# Recreation Specification — Context-Aware Code Generation Agent

This document is a complete, implementation-agnostic specification. Following
it reproduces the system in this repository from scratch, in any order, with
any team. Section numbers are requirements ("MUST/SHOULD"); rationale is
inline in *italics*.

---

## 1. Purpose and scope

Build a pipeline that, given (a) a natural-language **requirement** and (b) a
**target workspace** (an existing repository, possibly empty), produces
generated source files plus tests that:

1. implement the requirement,
2. match the existing codebase's structure/conventions (**context-aware**),
3. are validated by deterministic gates and a critic before delivery
   (**reliable**),
4. survive provider outages and malformed model output (**resilient**),
5. produce the same gate verdicts and file set for the same inputs
   (**consistent**),
6. are fully traceable node-by-node and call-by-call in Phoenix
   (**observable**).

Non-goals: direct writes to live code (output is staged), autonomous
deployment, unbounded agent loops.

## 2. Technology requirements

| Concern | Requirement |
|---|---|
| Language | Python ≥ 3.10 |
| Orchestration | LangGraph `StateGraph` with conditional edges + SQLite checkpointer |
| LLM abstraction | LangChain chat models |
| Observability | OpenTelemetry spans exported to Arize Phoenix (OTLP/HTTP), plus OpenInference `LangChainInstrumentor` for automatic LLM-call capture |
| Structured output | Pydantic v2 schemas via `with_structured_output`, with manual JSON extraction fallback |
| Providers | groq, gemini, claude, openai, kimi (Moonshot, OpenAI-compatible `https://api.moonshot.ai/v1`), glm (Zhipu, OpenAI-compatible `https://open.bigmodel.cn/api/paas/v4`), local (LM Studio OpenAI-compatible `http://localhost:1234/v1`, model Qwen2.5-1.5B) |

## 3. Architecture — pattern selection rationale

*Derived from the source pattern corpus (120-pattern catalog, 37-pipeline
guide's "decision ladder", KYC cross-cutting rules, Autonomous Software
Delivery blueprint). The decision ladder says: use a fixed workflow when the
steps are knowable — code generation's steps ARE knowable (plan → generate →
validate → test → review), so the topology is a fixed graph, with model
autonomy confined to bounded loops inside it.*

The five cross-cutting rules adopted verbatim:

1. **Grounding by construction** — the context pack is built by code from the
   real repo; the model cannot cite files that don't exist.
2. **Determinism boundary** — temperature 0 everywhere; JSON schema on every
   LLM output; everything checkable by code (syntax, tests, secret scan) is
   checked by code; code decides all routing.
3. **Model routing per node** — four roles (`gate`, `planner`, `coder`,
   `critic`), each with an independently configurable provider fallback chain;
   cheap/fast model for the gate, strong models for planning/coding/review.
   The critic chain MUST differ from the coder chain by default
   (generator-critic split).
4. **Observability + eval first-class** — every node wrapped in a span with
   domain attributes; every LLM call auto-instrumented.
5. **Cheap-to-expensive ordering** — plausibility gate before context harvest
   before planning before generation; static checks before test runs before
   LLM review.

## 4. State contract

A single `TypedDict` (`CodegenState`) that every node reads/writes. Keep data
**raw, not prompt-formatted**. Required keys:

```
requirement: str                workspace_dir: str
gate_verdict: str               gate_reasons: list[str]
context_pack: str               context_files: list[str]
plan: list[dict]                plan_summary: str
generated_files: dict[str,str]  static_errors: list[str]
static_fix_count: int           test_files: dict[str,str]
test_report: str                tests_passed: bool
review_verdict: str             review_feedback: str
revision_count: int             security_verdict: str
security_findings: list[str]    status: str
final_report: str
```

## 5. Structured-output schemas (Pydantic)

- `GateDecision`: `verdict ∈ {proceed, clarify, reject}`, `reasons`,
  `clarifying_questions`.
- `ContextQuery`: `keywords: list[str]`.
- `Plan`: `summary`, `tasks: list[PlanTask]`, `risks`;
  `PlanTask`: `file`, `action ∈ {create, modify}`, `description`, `depends_on`.
- `GeneratedFile`: `path`, `content`, `notes`.
- `GeneratedTests`: `files: list[GeneratedFile]`, `strategy`.
- `ReviewResult`: `verdict ∈ {approve, revise}`, `feedback`,
  `scores` (rubric: correctness, completeness, style_fit, safety — 1–5).
- `SecurityResult`: `verdict ∈ {pass, block}`, `findings`.

## 6. Graph topology (normative)

Nodes: `intake_gate, context_harvest, planner, codegen, static_check,
testgen, run_tests, reviewer, security_gate, finalize`.

Edges:

```
START → intake_gate
intake_gate → context_harvest       if gate_verdict == "proceed"
intake_gate → finalize              otherwise (clarify/reject)
context_harvest → planner → codegen → static_check
static_check → codegen              if static_errors AND static_fix_count ≤ MAX_STATIC_FIXES
static_check → testgen              otherwise
testgen → run_tests → reviewer
reviewer → codegen                  if verdict == "revise" AND revision_count < MAX_REVISIONS
reviewer → security_gate            otherwise
security_gate → finalize → END
```

Routing functions MUST be pure functions of state (no LLM calls). Test
failures route through the reviewer (not straight back to codegen) so the
revision prompt merges the failure report with rubric feedback in one pass.
Compile the graph with a SQLite checkpointer keyed by a CLI-provided
`thread_id`; set `recursion_limit ≈ 60`.

## 7. Node behaviors (normative)

1. **intake_gate** (role `gate`): classify the requirement as
   proceed/clarify/reject. Permissive bias: "clarify" only when a wrong guess
   would waste the run; "reject" for non-code or malicious requests.
2. **context_harvest**: (a) optionally ask the `gate` model for search
   keywords — failure here is non-fatal; (b) deterministically scan the
   workspace: collect source files (skip `.git`, venvs, `node_modules`,
   caches; cap file size ~200 KB), rank by keyword hits in path (×10) and
   content (capped ×0.5), boost convention-defining files (README,
   pyproject.toml, main.py…); (c) emit a context pack = file tree + top-N
   files (default 12) within a character budget (default 60 000), truncating
   individual files at ~8 000 chars. A missing workspace yields a
   "greenfield" pack, not an error.
3. **planner** (role `planner`): produce `Plan` from requirement + context
   pack. Prompt rules: reuse existing conventions, prefer modifying existing
   files, dependency-ordered minimal task list, explicit risks.
4. **codegen** (role `coder`): iterate plan tasks **sequentially in order**,
   one `GeneratedFile` per task; each prompt includes requirement, plan
   summary, context pack, all files already generated this run, and — on
   revision passes — a feedback block assembled from `static_errors`, the
   failing `test_report`, and `review_feedback`. The **plan's** file path is
   authoritative, not the model's. On completion, reset `static_errors`,
   `tests_passed`, `review_verdict` (downstream verdicts must be re-earned).
   *Sequential, not parallel fan-out: later files must see earlier ones for
   cross-file consistency.*
5. **static_check** (no LLM): `.py` must `ast.parse`; `.json` must load; no
   empty files; no TODO/placeholder markers. Increment `static_fix_count` on
   failure.
6. **testgen** (role `critic` — not the coder): generate pytest files under
   `tests/`, runnable offline, covering core behaviors + one edge case.
7. **run_tests** (no LLM): materialize context files + generated files +
   tests into a **fresh temp sandbox** (never the real workspace), write a
   `conftest.py` adding the sandbox root to `sys.path`, run
   `python -m pytest -x -q` with a hard timeout, capture the tail of the
   report, always clean up. Missing pytest → skip gracefully.
8. **reviewer** (role `critic`): rubric-scored review; "approve" requires
   full implementation + passing tests + all scores ≥ 4; otherwise "revise"
   with file-level actionable feedback; increment `revision_count` on revise.
9. **security_gate**: Layer 1 deterministic regex scan — hardcoded
   credentials, `eval(`/`exec(`, `pickle.loads`, `shell=True`,
   `verify=False`; any hit ⇒ block, regardless of the LLM layer. Layer 2 LLM
   review (`critic` role) reporting concrete findings only; LLM-layer failure
   is recorded as a finding, never silently skipped.
10. **finalize** (only node allowed to touch the real workspace): on halt,
    emit a report with gate reasons; on block, emit findings and write
    nothing; otherwise write generated + test files into
    `<workspace>/_codegen_output/` and emit a markdown run report (status,
    plan, files, test/review/security outcomes, revisions used). Terminal
    statuses: `success`, `completed:budget_exhausted`, `blocked:security`,
    `halted:clarify`, `halted:reject`.

## 8. Multi-LLM resilience layer (normative)

- **Factory**: one function `make_llm(provider, model?)` returning a LangChain
  chat model, temperature 0; kimi/glm/local reuse `ChatOpenAI` with a custom
  `base_url`. The graph must never reference a vendor SDK directly.
- **Router** `ResilientLLM(role, chain)`:
  - iterate the chain in order; per provider, up to `1 + LLM_MAX_RETRIES`
    attempts with exponential backoff (cap 8 s);
  - **circuit breaker** per provider: 3 consecutive failures open the circuit
    for 120 s, then one half-open probe;
  - record the serving provider + role as span attributes;
  - raise only after every provider in the chain fails (with the collected
    error list).
- **Structured output**: try native `with_structured_output`; on any failure,
  re-prompt for raw JSON (schema inlined) and extract the first balanced
  `{...}` object from the reply, stripping code fences — this is what makes a
  1.5B local model a viable fallback.
- **Chain resolution**: drop providers whose API-key env var is unset; if a
  chain empties, fall back to `["local"]` — the pipeline must run fully
  offline.

## 9. Observability (normative)

- `init_tracing()` called once before the first LLM call:
  `phoenix.otel.register(project, endpoint, batch=True)`; fallback to a plain
  OTLP/HTTP exporter to `<PHOENIX_ENDPOINT>/v1/traces`; final fallback no-op.
  Then `LangChainInstrumentor().instrument(tracer_provider=…)`.
- A `node_span(name, **attrs)` context manager wraps **every node body** and
  the whole pipeline run, recording exceptions and setting
  `codegen.*`-namespaced attributes: gate verdicts, context file/char counts,
  plan task count, revision number, static error count, tests passed, rubric
  scores, security verdict, final status, serving provider per LLM call.
- Telemetry failure must never fail the pipeline.

## 10. Configuration (env, with defaults)

```
CODEGEN_GATE_CHAIN=groq,local            CODEGEN_PLANNER_CHAIN=claude,openai,gemini
CODEGEN_CODER_CHAIN=claude,openai,glm,kimi   CODEGEN_CRITIC_CHAIN=openai,claude,gemini
CODEGEN_MAX_REVISIONS=3                  CODEGEN_MAX_STATIC_FIXES=2
CODEGEN_NODE_TIMEOUT_S=180               CODEGEN_LLM_MAX_RETRIES=2
CODEGEN_MAX_CONTEXT_FILES=12             CODEGEN_MAX_CONTEXT_CHARS=60000
PHOENIX_COLLECTOR_ENDPOINT=http://localhost:6006
PHOENIX_PROJECT_NAME=codegen-agent
LOCAL_SLM_BASE_URL=http://localhost:1234/v1   LOCAL_SLM_MODEL=qwen2.5-1.5b-instruct
<PROVIDER>_API_KEY / <PROVIDER>_MODEL per provider
```

## 11. CLI contract

`python -m codegen_agent.cli (--requirement TEXT | --requirement-file PATH)
[--workspace DIR] [--thread ID] [--checkpoint-db PATH] [-v]`

Streams node-level progress; prints the final markdown report; exit code 0
only for status `success`. Re-running with the same `--thread` resumes from
the last checkpoint.

## 12. Acceptance tests (all offline, no API keys)

1. The compiled graph contains exactly the ten nodes of §6.
2. Gate routing: proceed → context_harvest; clarify/reject → finalize.
3. Static-fix and revision loops respect their budgets (routing flips to the
   forward edge when the counter exceeds the bound).
4. `static_check` flags a Python syntax error and passes valid code.
5. JSON repair extracts a valid object from fenced/noisy SLM output.
6. The deterministic security layer blocks a hardcoded credential **with the
   LLM layer forced offline**.
7. Context harvest: missing workspace → greenfield pack; keyword-relevant
   file ranks first.

## 13. File layout

```
codegen_agent/{__init__,config,state,schemas,graph,cli}.py
codegen_agent/llm/{__init__,providers,router}.py
codegen_agent/context/{__init__,repo_context}.py
codegen_agent/observability/{__init__,tracing}.py
codegen_agent/nodes/{__init__,intake,planner,codegen,static_check,testgen,test_runner,reviewer,security,finalize}.py
tests/test_pipeline_units.py   examples/example_requirement.md
requirements.txt   .env.example   README.md   RECREATION_SPEC.md
```
