from opentelemetry import trace as trace_api
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from openinference.instrumentation.beeai import BeeAIInstrumentor

from anchor.adapters.beeai import install_beeai_adapter
from anchor.telemetry.runtime import runtime_resource_attributes


def setup_observability(span_collector: SpanProcessor) -> None:
    tracer_provider = TracerProvider(
        resource=Resource({"service.name": "beeai-agentic"}).merge(
            Resource(runtime_resource_attributes())
        )
    )

    tracer_provider.add_span_processor(span_collector)
    trace_api.set_tracer_provider(tracer_provider)

    install_beeai_adapter()
    BeeAIInstrumentor().instrument()
