# Agent Flow Diagram — files and functions

Rendered diagrams of the complete pipeline, annotated with the implementing
file and function for every step. GitHub renders the mermaid blocks natively.
Prose reference: [APPLICATION_FLOW.md](APPLICATION_FLOW.md).

## Main pipeline

Purple = calls an LLM through the resilient router · gray = pure deterministic
code · diamonds = routing functions in `graph.py` (pure functions of state, no
LLM).

```mermaid
flowchart TD
    CLI["CLI entry<br/><code>cli.py · main()</code><br/>init_tracing + build_checkpointed_graph"]
    IG["intake_gate<br/><code>nodes/intake.py · intake_gate()</code><br/>role: gate → GateDecision"]
    RAG{"route_after_gate()<br/><code>graph.py</code>"}
    CH["context_harvest<br/><code>nodes/planner.py · context_harvest()</code><br/>→ <code>context/repo_context.py · build_context_pack()</code>"]
    PL["planner<br/><code>nodes/planner.py · planner()</code><br/>role: planner → Plan"]
    CG["codegen<br/><code>nodes/codegen.py · codegen()</code><br/>role: coder · sequential per-file worker"]
    SC["static_check<br/><code>nodes/static_check.py · static_check()</code><br/>pure code: ast.parse / json.loads"]
    RAS{"route_after_static()<br/><code>graph.py</code>"}
    TG["testgen<br/><code>nodes/testgen.py · testgen()</code><br/>role: critic → GeneratedTests"]
    RT["run_tests<br/><code>nodes/test_runner.py · run_tests()</code><br/>sandboxed pytest via _materialize()"]
    RV["reviewer<br/><code>nodes/reviewer.py · reviewer()</code><br/>role: critic → ReviewResult"]
    RAR{"route_after_review()<br/><code>graph.py</code>"}
    SG["security_gate<br/><code>nodes/security.py · security_gate()</code><br/>_DETERMINISTIC_RULES + LLM layer"]
    FIN["finalize<br/><code>nodes/finalize.py · finalize()</code><br/>only node touching the workspace"]
    OUT["staged output<br/><code>_codegen_output/</code> + run report"]

    CLI --> IG --> RAG
    RAG -- proceed --> CH
    RAG -- "clarify / reject" --> FIN
    CH --> PL --> CG --> SC --> RAS
    RAS -- "errors, max 2 fixes" --> CG
    RAS -- clean --> TG --> RT --> RV --> RAR
    RAR -- "revise, max 3 revisions" --> CG
    RAR -- "approve / budget out" --> SG --> FIN --> OUT

    style CLI fill:#f1efe8,stroke:#5f5e5a,color:#2c2c2a
    style SC fill:#f1efe8,stroke:#5f5e5a,color:#2c2c2a
    style RT fill:#f1efe8,stroke:#5f5e5a,color:#2c2c2a
    style FIN fill:#f1efe8,stroke:#5f5e5a,color:#2c2c2a
    style OUT fill:#f1efe8,stroke:#5f5e5a,color:#2c2c2a
    style IG fill:#eeedfe,stroke:#534ab7,color:#26215c
    style CH fill:#eeedfe,stroke:#534ab7,color:#26215c
    style PL fill:#eeedfe,stroke:#534ab7,color:#26215c
    style CG fill:#eeedfe,stroke:#534ab7,color:#26215c
    style TG fill:#eeedfe,stroke:#534ab7,color:#26215c
    style RV fill:#eeedfe,stroke:#534ab7,color:#26215c
    style SG fill:#eeedfe,stroke:#534ab7,color:#26215c
```

Notes on the loops:

- `route_after_static()` sends syntax/JSON errors back to `codegen()` at most
  `CODEGEN_MAX_STATIC_FIXES` (2) times; the error list is injected into the
  regeneration prompt.
- `route_after_review()` sends critic feedback (merged with any failing test
  report) back at most `CODEGEN_MAX_REVISIONS` (3) times.
- `codegen()` resets `static_errors`, `tests_passed`, and `review_verdict` on
  every pass — regenerated code must re-earn every downstream verdict.

## Inside every LLM call — the resilience path
![alt text](image.png)
Reading the main diagram top to bottom:

main() in cli.py parses arguments, calls init_tracing(), builds the graph via build_checkpointed_graph() in graph.py, and streams it with a SQLite-checkpointed thread id.
intake_gate() (model role gate) returns a GateDecision; route_after_gate() sends clarify/reject down the right-side bypass straight to finalize() — nothing is generated.
context_harvest() calls build_context_pack() in repo_context.py to deterministically scan and rank the workspace; planner() (role planner) turns requirement + context pack into a typed Plan.
codegen() (role coder) generates each planned file sequentially — the two arrows entering its left and right edges are the bounded feedback loops: route_after_static() sends syntax/JSON errors back at most 2 times, and route_after_review() sends critic feedback back at most 3 times.
testgen() and reviewer() both run on the critic role — a different model chain than the coder, so the generator never grades its own work. run_tests() executes pytest in a throwaway sandbox via _materialize().
security_gate() combines a deterministic regex scan (_DETERMINISTIC_RULES) with an LLM review; finalize() is the only function allowed to touch the real workspace, staging everything under _codegen_output/.
Every purple box above goes through the same machinery when it needs a model. This second diagram is what happens inside a single LLM call — the resilience path in router.py, config.py, and providers.py:
![alt text](image-1.png)
![alt text](image-2.png)

Three diagrams above (rendered inline):

Main pipeline — all 10 graph nodes plus the CLI entry and staged output, each labeled with its implementing file and function; the three coral boxes are the routing functions in graph.py, with the two bounded loops back into codegen() (max 2 static fixes, max 3 revisions) and the clarify/reject bypass to finalize().
Resilient LLM call path — the machinery every model call passes through: llm_for_role() → chain_for_role() → invoke_structured() with JSON repair → the _run() retry loop → _CircuitBreaker → make_llm() → the seven providers, with the failure edge feeding back to the next provider in the chain.
Phoenix trace hierarchy — how init_tracing() and node_span() nest one run into pipeline → node → task → LLM call spans exported over OTLP to the Phoenix UI.
Every purple node above calls models only through this machinery.

```mermaid
flowchart TD
    N["LLM node needs a model<br/><code>llm/router.py · llm_for_role(role)</code>"]
    CR["resolve fallback chain<br/><code>config.py · Settings.chain_for_role()</code><br/>drops keyless providers · empty → [local]"]
    IS["<code>ResilientLLM.invoke_structured(schema)</code><br/>native with_structured_output()<br/>fallback: <code>_extract_json()</code> JSON repair"]
    RUN["<code>ResilientLLM._run()</code> provider loop<br/>retry ×CODEGEN_LLM_MAX_RETRIES · backoff ≤8 s"]
    CB["<code>_CircuitBreaker</code><br/>3 consecutive fails → open 120 s → half-open probe"]
    MK["<code>llm/providers.py · make_llm(provider)</code><br/>temperature 0 everywhere"]
    P1["groq · gemini · claude · openai<br/>(native LangChain integrations)"]
    P2["kimi · glm · local qwen2.5-1.5b<br/>(ChatOpenAI + base_url adapters)"]

    N --> CR --> IS --> RUN --> CB --> MK
    MK --> P1
    MK --> P2
    P1 -- "provider exhausted → next in chain" --> RUN
    P2 -- "provider exhausted → next in chain" --> RUN
```

On success the serving provider and role are stamped onto the current span
(`codegen.llm.provider`, `codegen.llm.role`). Only when every provider in the
chain fails does the call raise, carrying the full error list.

## Observability — one run, one trace

```mermaid
flowchart LR
    subgraph TRACE["node.pipeline span — one run (node_span in observability/tracing.py)"]
        direction TB
        NS["node.&lt;name&gt; span per node<br/>attrs: gate.verdict, plan.tasks,<br/>review.score.*, security.verdict ..."]
        TS["node.codegen.task span per file<br/>attrs: file, action"]
        LC["LLM call span (auto)<br/>OpenInference LangChainInstrumentor<br/>prompt · tokens · latency · provider"]
        NS --> TS --> LC
    end
    INIT["<code>init_tracing()</code><br/>phoenix.otel.register()<br/>fallback: _plain_otlp_provider() → no-op"] --> TRACE
    TRACE -- "OTLP/HTTP · /v1/traces" --> PHX["Phoenix UI<br/>localhost:6006<br/>project: codegen-agent"]
```

## Execution order of a successful run

| # | Function | File | Model role | Output |
|---|---|---|---|---|
| 1 | `main()` | `cli.py` | — | args, tracing, graph, thread id |
| 2 | `init_tracing()` | `observability/tracing.py` | — | Phoenix + LangChain instrumentation |
| 3 | `build_checkpointed_graph()` | `graph.py` | — | compiled graph + SqliteSaver |
| 4 | `intake_gate()` | `nodes/intake.py` | gate | `gate_verdict`, `gate_reasons` |
| 5 | `route_after_gate()` | `graph.py` | — | next edge |
| 6 | `context_harvest()` → `build_context_pack()` | `nodes/planner.py`, `context/repo_context.py` | gate (optional) | `context_pack`, `context_files` |
| 7 | `planner()` | `nodes/planner.py` | planner | `plan`, `plan_summary` |
| 8 | `codegen()` | `nodes/codegen.py` | coder | `generated_files` |
| 9 | `static_check()` | `nodes/static_check.py` | — | `static_errors` |
| 10 | `route_after_static()` | `graph.py` | — | loop or forward |
| 11 | `testgen()` | `nodes/testgen.py` | critic | `test_files` |
| 12 | `run_tests()` → `_materialize()` | `nodes/test_runner.py` | — | `tests_passed`, `test_report` |
| 13 | `reviewer()` | `nodes/reviewer.py` | critic | `review_verdict`, `review_feedback` |
| 14 | `route_after_review()` | `graph.py` | — | loop or forward |
| 15 | `security_gate()` | `nodes/security.py` | critic (layer 2) | `security_verdict`, `security_findings` |
| 16 | `finalize()` | `nodes/finalize.py` | — | `status`, `final_report`, staged files |
