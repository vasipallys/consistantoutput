"""OpenTelemetry + Arize Phoenix end-to-end observability.

Two layers of instrumentation, per the "observability + eval as first-class"
design rule from the source pattern docs:

1. Automatic: ``LangChainInstrumentor`` (OpenInference) captures every LLM
   call, prompt, completion, token usage, and tool invocation and exports it
   to Phoenix over OTLP.
2. Manual: ``node_span`` wraps each graph node so the Phoenix trace shows the
   pipeline topology (gate -> context -> plan -> codegen -> ...) with custom
   attributes: revision counts, gate verdicts, test results, provider used.

Falls back to a plain OTLP exporter when ``arize-phoenix-otel`` is not
installed, and to a no-op tracer when nothing is available, so the pipeline
never fails because observability infrastructure is down (resilience rule:
telemetry must not be a single point of failure).
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Any, Iterator

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from ..config import SETTINGS

logger = logging.getLogger(__name__)

_TRACER_NAME = "codegen-agent"
_initialized = False


def init_tracing() -> None:
    """Register the Phoenix OTel provider and instrument LangChain. Idempotent."""
    global _initialized
    if _initialized:
        return
    _initialized = True

    try:
        from phoenix.otel import register

        tracer_provider = register(
            project_name=SETTINGS.phoenix_project,
            endpoint=f"{SETTINGS.phoenix_endpoint}/v1/traces",
            batch=True,
        )
        logger.info("Phoenix OTel registered -> %s", SETTINGS.phoenix_endpoint)
    except Exception as exc:  # phoenix not installed or unreachable
        logger.warning("phoenix.otel unavailable (%s); using plain OTLP exporter", exc)
        tracer_provider = _plain_otlp_provider()

    try:
        from openinference.instrumentation.langchain import LangChainInstrumentor

        LangChainInstrumentor().instrument(tracer_provider=tracer_provider)
        logger.info("LangChain auto-instrumentation enabled")
    except Exception as exc:
        logger.warning("LangChain instrumentation unavailable: %s", exc)


def _plain_otlp_provider():
    """Fallback: raw OpenTelemetry SDK exporting OTLP/HTTP to Phoenix."""
    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        provider = TracerProvider(
            resource=Resource.create({"service.name": SETTINGS.phoenix_project})
        )
        provider.add_span_processor(
            BatchSpanProcessor(
                OTLPSpanExporter(endpoint=f"{SETTINGS.phoenix_endpoint}/v1/traces")
            )
        )
        trace.set_tracer_provider(provider)
        return provider
    except Exception as exc:
        logger.warning("OTLP exporter unavailable (%s); tracing is a no-op", exc)
        return trace.get_tracer_provider()


def get_tracer() -> trace.Tracer:
    return trace.get_tracer(_TRACER_NAME)


@contextmanager
def node_span(name: str, **attributes: Any) -> Iterator[trace.Span]:
    """Wrap a graph node in a span; records exceptions and custom attributes."""
    tracer = get_tracer()
    with tracer.start_as_current_span(f"node.{name}") as span:
        span.set_attribute("codegen.node", name)
        for key, value in attributes.items():
            if value is not None:
                span.set_attribute(f"codegen.{key}", _coerce(value))
        try:
            yield span
            span.set_status(Status(StatusCode.OK))
        except Exception as exc:
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR, str(exc)))
            raise


def _coerce(value: Any) -> Any:
    if isinstance(value, (str, bool, int, float)):
        return value
    return str(value)
