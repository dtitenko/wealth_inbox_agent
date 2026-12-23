from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from tests.test_pipeline import DATA, _extraction
from wia import tracing
from wia.extract import baseline, pipeline


def test_one_document_span_holds_the_steps(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(pipeline, "_tracer", provider.get_tracer("test"))
    monkeypatch.setattr(baseline, "extract", lambda *_: (_extraction(), {}, 1.0, "end_turn"))

    flags = pipeline.run((DATA / "d001.pdf").read_bytes(), "m")[4]

    locate, validate, document = exporter.get_finished_spans()
    assert (locate.name, validate.name, document.name) == ("locate", "validate", "document")
    assert document.parent is None and document.context
    for child in (locate, validate):
        assert child.parent and child.parent.span_id == document.context.span_id
    assert document.attributes and any(":" in f for f in flags)
    # check names only: the part after the colon can be an ISIN
    assert document.attributes["wia.review_flags"] == tuple(sorted({f.split(":")[0] for f in flags}))


def test_setup_is_off_without_keys(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "")  # as in an unfilled copy of example.env
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    before = trace.get_tracer_provider()
    tracing.setup()
    assert trace.get_tracer_provider() is before
