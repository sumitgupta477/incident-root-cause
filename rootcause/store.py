"""Spans in one SQLite file, written by the receiver and read by the investigator."""
import json
import sqlite3
from dataclasses import dataclass, field

SCHEMA = """
CREATE TABLE IF NOT EXISTS spans (
  trace_id TEXT, span_id TEXT, parent_id TEXT, service TEXT, name TEXT, kind TEXT,
  start_ns INTEGER, end_ns INTEGER, error TEXT, attrs TEXT,
  PRIMARY KEY (trace_id, span_id)
);
CREATE INDEX IF NOT EXISTS spans_start ON spans (start_ns);
"""


@dataclass
class Span:
    trace_id: str
    span_id: str
    parent_id: str
    service: str
    name: str
    kind: str            # "server", "client" or "internal"
    start_ns: int
    end_ns: int
    error: str = ""      # empty when the span succeeded
    attrs: dict = field(default_factory=dict)

    @property
    def ms(self):
        return (self.end_ns - self.start_ns) / 1e6


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=30, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def add(self, spans):
        with self.db:
            self.db.executemany(
                "INSERT OR REPLACE INTO spans VALUES (?,?,?,?,?,?,?,?,?,?)",
                [(s.trace_id, s.span_id, s.parent_id, s.service, s.name, s.kind,
                  s.start_ns, s.end_ns, s.error, json.dumps(s.attrs)) for s in spans])

    def between(self, start_ns, end_ns):
        rows = self.db.execute(
            "SELECT * FROM spans WHERE start_ns >= ? AND start_ns < ?", (start_ns, end_ns))
        return [Span(*r[:9], json.loads(r[9])) for r in rows]
