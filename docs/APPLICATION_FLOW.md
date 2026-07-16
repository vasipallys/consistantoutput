# Application Flow — Complete Reference

End-to-end flow of the context-aware code-generation agent: every phase, the
state each node reads and writes, every routing rule, the resilience layer
under every LLM call, and what lands in Phoenix.

Companion documents: [README.md](../README.md) (quick start, configuration),
[RECREATION_SPEC.md](../RECREATION_SPEC.md) (normative rebuild spec),
[FLOW_DIAGRAM.md](FLOW_DIAGRAM.md) (rendered mermaid diagrams with files and
function names).

---

## 1. Big picture

```
CLI ─ init tracing ─ build graph (SQLite checkpoint)
 │
 ▼
intake_gate ──clarify/reject──────────────────────────────┐
 │ proceed                                                │
context_harvest → planner → codegen → static_check        │
                     ▲          ▲          │errors ≤2x    │
                     │          └──────────┘              │
                     │                     │clean         │
                     │              testgen → run_tests   │
                     │revise ≤3x               │          │
                     └──────────── reviewer ◄──┘          │
                                      │approve/budget     │
                                security_gate             │
                                      │                   │
                                  finalize ◄──────────────┘
                                      │
                          _codegen_output/ + report
```

Design invariants (from the source pattern corpus):

1. **Fixed topology, bounded autonomy** — the steps of code generation are
   knowable, so the shape is a fixed graph; the model only has freedom
   *inside* nodes, and every backward loop has a hard budget.
2. **Grounding by construction** — the model can only see code that really
   exists in the workspace.
3. **Determinism boundary** — temperature 0 everywhere; JSON schema on every
   model output; everything checkable by code is checked by code; all routing
   is pure functions of state.
4. **Generator-critic split** — the coder never grades its own work.
5. **Cheap-to-expensive ordering** — a cheap gate runs before any expensive
   planning/generation; static checks run before test runs before LLM review.

---

## 2. Phase 0 — Startup (`codegen_agent/cli.py`)

| Step | What happens | Failure behavior |
|---|---|---|
| Parse args | requirement (inline or file), `--workspace`, optional `--thread`, `--checkpoint-db` | argparse error |
| `init_tracing()` | Phoenix OTel provider + OpenInference `LangChainInstrumentor` | degrades: Phoenix → plain OTLP → no-op; never fails the run |
| `build_checkpointed_graph()` | compiles the `StateGraph` with a SQLite checkpointer | — |
| Stream | root span `node.pipeline` opens; graph streams with `recursion_limit=60` | any uncaught node error is recorded on the span and surfaces to the CLI |

Initial state:

```python
{"requirement": ..., "workspace_dir": ..., "revision_count": 0, "static_fix_count": 0}
```

**Resume-safe sessions:** state is checkpointed to SQLite after every node.
Re-running with the same `--thread` id resumes from the last completed node
instead of restarting — a crash mid-run loses at most one node of work.

---

## 3. The pipeline, node by node

### 3.1 `intake_gate` — plausibility gate

- **LLM role:** `gate` (default chain `groq → local`; cheapest models).
- **Reads:** `requirement`, `workspace_dir`.
- **Writes:** `gate_verdict`, `gate_reasons`.
- Returns a structured `GateDecision`:
  - `proceed` — actionable (imperfect is fine; reasonable defaults may be assumed)
  - `clarify` — critically ambiguous; carries clarifying questions
  - `reject` — not a code-generation request, or malicious
- **Routing** (`route_after_gate`, pure code):
  `proceed` → `context_harvest`; otherwise → `finalize` (halt report, nothing generated).

### 3.2 `context_harvest` — grounded repository context

- **LLM role:** `gate`, one optional call for search keywords — **non-fatal**
  if it fails (deterministic keyword extraction from the requirement still applies).
- **Reads:** `requirement`, `workspace_dir`. **Writes:** `context_pack`, `context_files`.
- Deterministic scan (`context/repo_context.py`):
  1. Walk the workspace; skip `.git`, venvs, `node_modules`, caches; keep
     source/config/doc extensions ≤ 200 KB.
  2. Rank by relevance: keyword hit in a file *path* = 10 points; hits in
     *content* = 0.5/hit (capped at 20 hits); convention-defining files
     (`README.md`, `pyproject.toml`, `main.py`, …) get +5.
  3. Emit the context pack: repo tree + top 12 files within a 60,000-char
     budget, individual files truncated at ~8,000 chars.
- Missing/empty workspace ⇒ "greenfield" pack, not an error.

### 3.3 `planner` — typed implementation plan

- **LLM role:** `planner` (default `claude → openai → gemini`).
- **Reads:** `requirement`, `context_pack`. **Writes:** `plan`, `plan_summary`.
- Output schema `Plan`: summary, risks, and dependency-ordered `PlanTask`s —
  each names exactly one file, an action (`create`/`modify`), and a precise description.
- Prompt rules: match existing conventions, prefer modifying existing files,
  minimal file set, list concrete risks.

### 3.4 `codegen` — bounded sequential worker (the optimizer)

- **LLM role:** `coder` (default `claude → openai → glm → kimi`).
- **Reads:** `plan`, `context_pack`, `generated_files`, and — on revision
  passes — `static_errors`, `test_report`, `review_feedback`.
- **Writes:** `generated_files`; **resets** `static_errors`, `tests_passed`,
  `review_verdict` (regenerated code must re-earn every downstream verdict).
- Tasks run **sequentially in plan order** — file N is generated with the full
  content of files 1…N−1 in its prompt. This, not sampling tricks, is the core
  cross-file consistency mechanism.
- The **plan's** file path is authoritative; the model cannot rename or add files.
- Each task gets its own child span (`node.codegen.task`).

### 3.5 `static_check` — deterministic gate (no LLM)

- **Reads:** `generated_files`. **Writes:** `static_errors`, `static_fix_count`.
- Checks in pure Python: `.py` must `ast.parse`; `.json` must load; no empty
  files; no TODO/placeholder markers.
- **Routing** (`route_after_static`): errors and `static_fix_count ≤ 2` →
  back to `codegen` with the exact error list; otherwise → `testgen`.
- Identical inputs ⇒ identical verdicts, every run.

### 3.6 `testgen` — verification authoring

- **LLM role:** `critic` — deliberately **not** the coder chain.
- **Reads:** `requirement`, `generated_files`. **Writes:** `test_files`.
- Pytest files forced under `tests/`, offline-runnable (no network/services),
  covering core behaviors plus at least one edge case; mock at boundaries.

### 3.7 `run_tests` — sandboxed execution (no LLM)

- **Reads:** `context_files`, `generated_files`, `test_files`.
  **Writes:** `tests_passed`, `test_report`.
- Materializes context files + generated files + tests into a **fresh temp
  sandbox** — the real workspace is never touched — adds a `conftest.py` for
  imports, runs `python -m pytest -x -q` under a hard timeout
  (`CODEGEN_NODE_TIMEOUT_S`, default 180 s), keeps the report tail, always
  deletes the sandbox.
- No tests generated ⇒ pass-through; pytest missing ⇒ gate skipped with a
  note, not a crash; timeout ⇒ failure with a clear report.
- **Routing:** always → `reviewer` (failures are folded into review feedback
  so one revision pass fixes both).

### 3.8 `reviewer` — critic (the evaluator)

- **LLM role:** `critic` (default `openai → claude → gemini`).
- **Reads:** `requirement`, `context_pack`, `generated_files`, `test_report`.
- **Writes:** `review_verdict`, `review_feedback`, increments
  `revision_count` on revise.
- Rubric, scored 1–5 each: correctness, completeness, style_fit, safety.
  `approve` requires full implementation + passing tests + all scores ≥ 4;
  otherwise `revise` with file-level actionable feedback.
- **Routing** (`route_after_review`): `revise` and `revision_count < 3` →
  back to `codegen`; `approve` or budget exhausted → `security_gate`.

### 3.9 `security_gate` — two-layer guardrail, fail-closed

- **Reads:** `generated_files`. **Writes:** `security_verdict`, `security_findings`.
- **Layer 1 — deterministic regex scan (cannot be prompt-injected):**
  hardcoded credentials, `eval(`/`exec(`, `pickle.loads`,
  `subprocess(..., shell=True)`, `verify=False`. Any hit blocks, regardless
  of anything a model says.
- **Layer 2 — LLM review** (`critic` role): concrete, exploitable findings
  only. If this layer errors, the failure is **recorded as a finding** —
  never silently skipped.
- Verdict: `block` if layer 1 hit anything or layer 2 says block; else `pass`.

### 3.10 `finalize` — the only node that touches the real workspace

| Condition | Action | Terminal status |
|---|---|---|
| Gate halted the run | report with reasons / clarifying questions; nothing written | `halted:clarify` / `halted:reject` |
| Security blocked | report with findings; nothing written | `blocked:security` |
| Reviewer approved | write files + tests to `<workspace>/_codegen_output/`; full report | `success` |
| Budgets exhausted without approval | same write + report, flagged for closer human review | `completed:budget_exhausted` |

Output is **staged**, never written over live code — the human reviews the
diff and applies it. The CLI prints the report and exits `0` only on `success`.

---

## 4. State contract — who reads / writes what

| State key | Written by | Read by |
|---|---|---|
| `requirement`, `workspace_dir` | CLI | nearly every node |
| `gate_verdict`, `gate_reasons` | intake_gate | router, finalize |
| `context_pack`, `context_files` | context_harvest | planner, codegen, reviewer, run_tests |
| `plan`, `plan_summary` | planner | codegen, finalize |
| `generated_files` | codegen | static_check, testgen, run_tests, reviewer, security_gate, finalize |
| `static_errors`, `static_fix_count` | static_check (reset by codegen) | router, codegen (feedback) |
| `test_files` | testgen | run_tests, finalize |
| `tests_passed`, `test_report` | run_tests (reset by codegen) | reviewer, codegen (feedback), finalize |
| `review_verdict`, `review_feedback`, `revision_count` | reviewer (verdict reset by codegen) | router, codegen (feedback), finalize |
| `security_verdict`, `security_findings` | security_gate | finalize |
| `status`, `final_report` | finalize | CLI |

Data is kept **raw, not prompt-formatted**, so every node can reuse it safely.

---

## 5. Under every LLM call — the resilience layer (`llm/router.py`)

Every model call in every node goes through `ResilientLLM(role, chain)`:

```
for provider in chain (skipping: no API key, circuit open):
    for attempt in 1 + CODEGEN_LLM_MAX_RETRIES:
        try call → success: close circuit, stamp provider on span, return
        fail: record failure, exponential backoff (1s, 2s, 4s… cap 8s)
    provider exhausted → fall through to next provider
all providers failed → raise with the full error list
```

- **Circuit breaker** per provider: 3 consecutive failures open the circuit
  for 120 s; after cooldown one half-open probe is allowed.
- **Structured output, two paths:** native `with_structured_output(schema)`
  first; on any failure, re-prompt for raw JSON (schema inlined) and extract
  the first balanced `{...}` from the reply, stripping code fences. This
  second path is what makes the local 1.5B Qwen a viable last resort —
  it needs no native tool-calling.
- **Chain resolution** (`config.py`): providers without API keys are dropped
  at startup; an empty chain falls back to `["local"]`, so the pipeline runs
  fully offline.

Provider matrix:

| Provider | Integration | Endpoint |
|---|---|---|
| Groq | `langchain-groq` | native |
| Gemini | `langchain-google-genai` | native |
| Claude | `langchain-anthropic` | native |
| OpenAI | `langchain-openai` | native |
| KIMI (Moonshot) | `ChatOpenAI` + base_url | `https://api.moonshot.ai/v1` |
| GLM (Zhipu) | `ChatOpenAI` + base_url | `https://open.bigmodel.cn/api/paas/v4` |
| Local Qwen2.5-1.5B | `ChatOpenAI` + base_url | `http://localhost:1234/v1` (LM Studio) |

Role → chain defaults (all overridable via env):

| Role | Used by | Default chain |
|---|---|---|
| `gate` | intake_gate, context keywords | `groq, local` |
| `planner` | planner | `claude, openai, gemini` |
| `coder` | codegen | `claude, openai, glm, kimi` |
| `critic` | testgen, reviewer, security layer 2 | `openai, claude, gemini` |

---

## 6. Observability — what one run looks like in Phoenix

Trace hierarchy:

```
node.pipeline                          ← whole run, thread_id
├── node.intake_gate                   ← gate.verdict
│   └── LLM call (auto-instrumented)   ← prompt, completion, tokens, latency
├── node.context_harvest               ← context.files, context.chars
├── node.planner                       ← plan.tasks
├── node.codegen                       ← revision, has_feedback, files_generated
│   ├── node.codegen.task (file=...)   ← one per plan task
│   │   └── LLM call
│   └── ...
├── node.static_check                  ← static.errors, static.passed
├── node.testgen                       ← tests.files
├── node.run_tests                     ← tests.passed
├── node.reviewer                      ← review.verdict, review.score.*
├── node.security_gate                 ← security.verdict, security.findings
└── node.finalize                      ← final.status
```

- All custom attributes are namespaced `codegen.*`; each LLM call also carries
  `codegen.llm.provider` and `codegen.llm.role`, so you can see exactly which
  vendor served each step and where fallbacks happened.
- Two instrumentation layers: OpenInference auto-capture for every LangChain
  model call, and manual `node_span` wrappers for pipeline topology.
- Failures: exceptions are recorded on the span with ERROR status before
  propagating.
- Telemetry is never load-bearing: Phoenix down ⇒ plain OTLP ⇒ no-op.

Run Phoenix locally: `python -m phoenix.server.main serve` → UI at
`http://localhost:6006`, project `codegen-agent`.

---

## 7. Budgets and knobs (env)

| Variable | Default | Bounds what |
|---|---|---|
| `CODEGEN_MAX_REVISIONS` | 3 | evaluator-optimizer loop (reviewer → codegen) |
| `CODEGEN_MAX_STATIC_FIXES` | 2 | static-error fix loop (static_check → codegen) |
| `CODEGEN_NODE_TIMEOUT_S` | 180 | sandboxed pytest run |
| `CODEGEN_LLM_MAX_RETRIES` | 2 | per-provider retry count |
| `CODEGEN_MAX_CONTEXT_FILES` / `_CHARS` | 12 / 60000 | context pack size |
| graph `recursion_limit` | 60 | absolute step ceiling for the whole run |

Worst case with defaults: 1 initial generation + 2 static fixes + 3 review
revisions, then the run terminates as `completed:budget_exhausted` — the graph
cannot loop indefinitely under any model behavior.

---

## 8. End-to-end example

```bash
python -m codegen_agent.cli \
  --requirement-file examples/example_requirement.md \
  --workspace . --thread rate-limiter-1
```

Typical successful run: gate proceeds → context pack built from this repo →
plan (e.g. `codegen_agent/utils/rate_limiter.py`, create) → file generated →
AST clean → tests generated → pytest green in sandbox → reviewer approves
(scores ≥ 4) → security pass → files staged in `_codegen_output/`, report
printed, exit 0 — and one complete trace in Phoenix.

Interrupted? Re-run the identical command with the same `--thread
rate-limiter-1` and it resumes from the last checkpoint.

---

## 9. File map

| Path | Responsibility |
|---|---|
| `codegen_agent/cli.py` | entry point, streaming progress, report |
| `codegen_agent/graph.py` | topology, routing functions, checkpointer |
| `codegen_agent/state.py` | `CodegenState` contract |
| `codegen_agent/schemas.py` | all structured-output schemas |
| `codegen_agent/config.py` | provider registry, role chains, budgets |
| `codegen_agent/llm/providers.py` | 7-provider chat-model factory |
| `codegen_agent/llm/router.py` | retry, fallback, circuit breaker, JSON repair |
| `codegen_agent/context/repo_context.py` | deterministic repo scan + ranking |
| `codegen_agent/observability/tracing.py` | Phoenix/OTel init, `node_span` |
| `codegen_agent/nodes/*.py` | one module per pipeline stage |
| `tests/test_pipeline_units.py` | offline tests for the deterministic core |
