"""Central configuration: provider registry, role routing, pipeline budgets.

Design rule from the source pattern docs: "Model routing per node — cheap fast
model for plausibility/classification/routing; a stronger model only for the
judge and narrative nodes." Roles map to fallback chains so a provider outage
degrades gracefully instead of failing the run.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()

# ---------------------------------------------------------------------------
# Provider registry
# ---------------------------------------------------------------------------

SUPPORTED_PROVIDERS = ("groq", "gemini", "claude", "openai", "kimi", "glm", "local")

DEFAULT_MODELS = {
    "groq": os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"),
    "gemini": os.getenv("GEMINI_MODEL", "gemini-2.0-flash"),
    "claude": os.getenv("CLAUDE_MODEL", "claude-sonnet-4-5"),
    "openai": os.getenv("OPENAI_MODEL", "gpt-4o"),
    "kimi": os.getenv("KIMI_MODEL", "moonshot-v1-32k"),
    "glm": os.getenv("GLM_MODEL", "glm-4-plus"),
    "local": os.getenv("LOCAL_SLM_MODEL", "qwen2.5-1.5b-instruct"),
}

# OpenAI-compatible endpoints for providers without dedicated SDK integrations.
OPENAI_COMPATIBLE_BASE_URLS = {
    "kimi": os.getenv("KIMI_BASE_URL", "https://api.moonshot.ai/v1"),
    "glm": os.getenv("GLM_BASE_URL", "https://open.bigmodel.cn/api/paas/v4"),
    "local": os.getenv("LOCAL_SLM_BASE_URL", "http://localhost:1234/v1"),
}

API_KEY_ENV = {
    "groq": "GROQ_API_KEY",
    "gemini": "GOOGLE_API_KEY",
    "claude": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "kimi": "KIMI_API_KEY",
    "glm": "GLM_API_KEY",
    "local": "",  # LM Studio ignores the key
}


def provider_available(provider: str) -> bool:
    """A provider is usable when its API key is set (local SLM always is)."""
    if provider == "local":
        return True
    env = API_KEY_ENV.get(provider)
    return bool(env and os.getenv(env))


# ---------------------------------------------------------------------------
# Role -> fallback-chain routing
# ---------------------------------------------------------------------------

def _chain(env_var: str, default: str) -> list[str]:
    raw = os.getenv(env_var, default)
    chain = [p.strip().lower() for p in raw.split(",") if p.strip()]
    bad = [p for p in chain if p not in SUPPORTED_PROVIDERS]
    if bad:
        raise ValueError(f"{env_var} contains unsupported providers: {bad}")
    return chain


@dataclass(frozen=True)
class Settings:
    """Immutable pipeline settings resolved once at startup."""

    # Role routing (cheap-to-expensive ordering per the pattern docs)
    gate_chain: list[str] = field(
        default_factory=lambda: _chain("CODEGEN_GATE_CHAIN", "groq,local"))
    planner_chain: list[str] = field(
        default_factory=lambda: _chain("CODEGEN_PLANNER_CHAIN", "claude,openai,gemini"))
    coder_chain: list[str] = field(
        default_factory=lambda: _chain("CODEGEN_CODER_CHAIN", "claude,openai,glm,kimi"))
    critic_chain: list[str] = field(
        default_factory=lambda: _chain("CODEGEN_CRITIC_CHAIN", "openai,claude,gemini"))

    # Budgets — every loop in the graph is bounded ("bounded agent loop")
    max_revisions: int = int(os.getenv("CODEGEN_MAX_REVISIONS", "3"))
    max_static_fixes: int = int(os.getenv("CODEGEN_MAX_STATIC_FIXES", "2"))
    node_timeout_s: int = int(os.getenv("CODEGEN_NODE_TIMEOUT_S", "180"))
    llm_max_retries: int = int(os.getenv("CODEGEN_LLM_MAX_RETRIES", "2"))

    # Context harvest limits
    max_context_files: int = int(os.getenv("CODEGEN_MAX_CONTEXT_FILES", "12"))
    max_context_chars: int = int(os.getenv("CODEGEN_MAX_CONTEXT_CHARS", "60000"))

    # Observability
    phoenix_endpoint: str = os.getenv("PHOENIX_COLLECTOR_ENDPOINT", "http://localhost:6006")
    phoenix_project: str = os.getenv("PHOENIX_PROJECT_NAME", "codegen-agent")

    def chain_for_role(self, role: str) -> list[str]:
        chains = {
            "gate": self.gate_chain,
            "planner": self.planner_chain,
            "coder": self.coder_chain,
            "critic": self.critic_chain,
        }
        if role not in chains:
            raise KeyError(f"Unknown role: {role}")
        # Keep only providers with credentials; always keep local as last resort.
        usable = [p for p in chains[role] if provider_available(p)]
        if not usable:
            usable = ["local"]
        return usable


SETTINGS = Settings()
