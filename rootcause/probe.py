"""The part an application imports: records what the investigator needs.

Standard OpenTelemetry tracing says that a request was slow and which queries
it ran. Three more facts are needed to blame a line of code, so this adds:

  * on every query: the file, line and function that ran it, the number of
    rows it fetched, and a hash of its parameters (never their values)
  * on every request: the CPU time its thread used, and the response size
"""
import hashlib
import os
import sys
import time

import psycopg
from flask import g
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.flask import FlaskInstrumentor
from opentelemetry.instrumentation.requests import RequestsInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

tracer = trace.get_tracer("rootcause.probe")
_OWN_FILE = os.path.abspath(__file__)
_ROOT = os.getcwd()


def _caller():
    """The innermost frame of application code (not a library, not this file)."""
    frame = sys._getframe(1)
    while frame:
        path = os.path.abspath(frame.f_code.co_filename)
        if (path != _OWN_FILE and path.startswith(_ROOT + os.sep)
                and "site-packages" not in path):
            return os.path.relpath(path, _ROOT), frame.f_lineno, frame.f_code.co_name
        frame = frame.f_back
    return "unknown", 0, "unknown"


def traced(base=psycopg.Cursor):
    """A psycopg cursor class that records every query it runs."""
    return type("TracedCursor", (_Traced, base), {})


class _Traced:
    def execute(self, query, params=None, **kwargs):
        path, line, function = _caller()
        with tracer.start_as_current_span("db.query", kind=trace.SpanKind.CLIENT) as span:
            span.set_attributes({
                "db.system.name": "postgresql",
                "db.query.text": str(query),
                "rootcause.params_hash": hashlib.blake2b(repr(params).encode(), digest_size=8).hexdigest(),
                "code.file.path": path,
                "code.line.number": line,
                "code.function.name": function,
            })
            super().execute(query, params, **kwargs)
            span.set_attribute("db.response.returned_rows", max(self.rowcount, 0))
        return self


def install(app, service, endpoint=None):
    """Trace a Flask app and send its spans to the investigator's receiver."""
    endpoint = endpoint or os.environ.get("ROOTCAUSE_ENDPOINT", "http://127.0.0.1:4318")
    provider = TracerProvider(resource=Resource.create({"service.name": service}))
    provider.add_span_processor(BatchSpanProcessor(
        OTLPSpanExporter(endpoint=f"{endpoint}/v1/traces"),
        max_queue_size=50_000, schedule_delay_millis=500, max_export_batch_size=512))
    trace.set_tracer_provider(provider)
    FlaskInstrumentor().instrument_app(app)
    RequestsInstrumentor().instrument()

    @app.before_request
    def start_cpu_clock():
        g.rootcause_cpu = time.thread_time()

    @app.after_request
    def record_cost(response):
        span = trace.get_current_span()
        if "rootcause_cpu" in g:
            span.set_attribute("rootcause.cpu_ms", (time.thread_time() - g.rootcause_cpu) * 1000)
        span.set_attribute("http.response.body.size", response.calculate_content_length() or 0)
        return response


__all__ = ["traced", "install"]
