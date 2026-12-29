"""A small OTLP/HTTP trace receiver, so any OpenTelemetry app can send here."""
import gzip
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest, ExportTraceServiceResponse)

from .store import Span, Store

KINDS = {2: "server", 3: "client"}


def _value(v):
    kind = v.WhichOneof("value")
    return getattr(v, kind) if kind in ("string_value", "int_value", "double_value", "bool_value") else str(v)


def _error(span):
    if span.status.code != 2:
        return ""
    for event in span.events:
        for a in event.attributes:
            if a.key == "exception.type":
                return a.value.string_value
    return span.status.message or "error"


def decode(body):
    request = ExportTraceServiceRequest.FromString(body)
    for resource in request.resource_spans:
        labels = {a.key: _value(a.value) for a in resource.resource.attributes}
        service = str(labels.get("service.name", "unknown"))
        for scope in resource.scope_spans:
            for s in scope.spans:
                yield Span(s.trace_id.hex(), s.span_id.hex(), s.parent_span_id.hex(), service,
                           s.name, KINDS.get(s.kind, "internal"), s.start_time_unix_nano,
                           s.end_time_unix_nano, _error(s), {a.key: _value(a.value) for a in s.attributes})


def make_server(db_path, host="127.0.0.1", port=4318):
    store, lock = Store(db_path), threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def reply(self, code, body=b""):
            self.send_response(code)
            self.send_header("Content-Type", "application/x-protobuf")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.reply(200 if self.path == "/healthz" else 404)

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if self.path != "/v1/traces":
                return self.reply(404)
            try:
                if self.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                spans = list(decode(body))
            except (DecodeError, OSError, EOFError):
                return self.reply(400)
            with lock:
                store.add(spans)
            self.reply(200, ExportTraceServiceResponse().SerializeToString())

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer((host, port), Handler)
