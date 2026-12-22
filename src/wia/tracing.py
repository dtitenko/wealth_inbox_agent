"""Send traces to Langfuse over OTLP. Off unless the Langfuse keys are set."""

import base64
import os

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor


def setup() -> None:
    """Call once, before the first extraction. Remaining spans are sent when the process exits."""
    public, secret = os.environ.get("LANGFUSE_PUBLIC_KEY"), os.environ.get("LANGFUSE_SECRET_KEY")
    if not (public and secret):
        return
    base = os.environ.get("LANGFUSE_BASE_URL") or "https://cloud.langfuse.com"
    exporter = OTLPSpanExporter(
        endpoint=f"{base.rstrip('/')}/api/public/otel/v1/traces",
        headers={
            "Authorization": "Basic " + base64.b64encode(f"{public}:{secret}".encode()).decode(),
            "x-langfuse-ingestion-version": "4",  # without it, traces can take 10 minutes to show up
        },
    )
    provider = TracerProvider()
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
