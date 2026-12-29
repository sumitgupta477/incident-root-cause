"""The investigator: compares an incident with a healthy period and explains it.

It uses fixed rules, not machine learning, and works in four steps:

  1. Symptoms.  Which endpoints got slower or started failing?
  2. Work.      For every endpoint and every line that runs a query: how much
                work does ONE request do now, compared with before?
  3. Cause.     A slow endpoint doing the same work as before is a victim. A
                line of code doing much more work per request is a suspect.
                Suspects are ranked by the total time they added.
  4. Evidence.  Every verdict carries the numbers it was based on.

It knows nothing about the demo shop: no service, route or fault names.
"""
import re
import statistics
from collections import defaultdict
from dataclasses import asdict, dataclass, field

# An endpoint is a symptom if p95 or the median doubles AND rises by this many ms
# (the median still works when a few bad requests leak into the healthy period),
# or if this share of its requests newly fail.
SLOWER_RATIO, SLOWER_MS, FAILING_SHARE = 2.0, 30.0, 0.05
MIN_REQUESTS = 5          # fewer than this is noise
MIN_CALLS = 8             # repeated queries per request before it matters
GROWTH = 3.0              # "much more work" than before, per request
MIN_ROWS = 1000           # rows fetched per request before it matters
MAX_BYTES_PER_ROW = 5.0   # sent to the user per row fetched; less = thrown away
TRAFFIC_GROWTH = 2.0


@dataclass
class Suspect:
    kind: str
    service: str
    endpoint: str
    file: str
    line: int
    function: str
    query: str
    added_ms_per_second: float     # request time this line's endpoint added
    evidence: list = field(default_factory=list)


@dataclass
class Symptom:
    service: str
    endpoint: str
    p95_before_ms: float
    p95_now_ms: float
    failing_before: float
    failing_now: float
    role: str = "victim"           # "cause", "waiting on cause" or "victim"


@dataclass
class Verdict:
    status: str                    # healthy | cause_found | traffic | unexplained
    summary: str
    symptoms: list = field(default_factory=list)
    suspects: list = field(default_factory=list)

    def to_dict(self):
        return asdict(self)


def fingerprint(sql):
    """Queries that differ only in literal values count as the same query."""
    sql = re.sub(r"\s+", " ", sql).strip()
    sql = re.sub(r"'(?:[^']|'')*'", "?", sql)
    return re.sub(r"\b\d+(?:\.\d+)?\b", "?", sql)


def _p95(values):
    values = sorted(values)
    return values[min(len(values) - 1, int(len(values) * 0.95))] if values else 0.0


def _median(values):
    return statistics.median(values) if values else 0.0


class Period:
    """All spans of one time window, grouped by endpoint and by query line."""

    def __init__(self, spans, seconds):
        self.seconds = max(seconds, 1e-9)
        self.by_id = {(s.trace_id, s.span_id): s for s in spans}
        self.requests = defaultdict(list)                       # endpoint -> server spans
        for s in spans:
            if s.kind == "server" and s.attrs.get("http.route"):
                self.requests[self.endpoint(s)].append(s)
        per_request = defaultdict(lambda: defaultdict(list))    # request -> line -> queries
        self.calls_to = defaultdict(set)                        # endpoint -> endpoints it calls
        for s in spans:
            if "db.query.text" in s.attrs:
                owner = self.owner(s)
                if owner:
                    per_request[(owner.trace_id, owner.span_id)][self.line(s)].append(s)
            elif s.kind == "server":
                owner = self.owner(s)
                if owner:
                    self.calls_to[self.endpoint(owner)].add(self.endpoint(s))
        self.queries = per_request

    @staticmethod
    def endpoint(s):
        method = s.attrs.get("http.request.method") or s.attrs.get("http.method") or ""
        return s.service, f"{method} {s.attrs.get('http.route', s.name)}".strip()

    @staticmethod
    def line(s):
        a = s.attrs
        return (a.get("code.file.path", "unknown"), a.get("code.function.name", "unknown"),
                a.get("code.line.number", 0), fingerprint(a["db.query.text"]))

    def owner(self, s):
        """The request (server span) that this span was part of."""
        seen = 0
        s = self.by_id.get((s.trace_id, s.parent_id))
        while s and s.kind != "server" and seen < 100:
            s, seen = self.by_id.get((s.trace_id, s.parent_id)), seen + 1
        return s

    def rate(self, endpoint):
        return len(self.requests[endpoint]) / self.seconds

    def p95(self, endpoint):
        return _p95([s.ms for s in self.requests[endpoint]])

    def median(self, endpoint):
        return _median([s.ms for s in self.requests[endpoint]])

    def failing(self, endpoint):
        spans = self.requests[endpoint]
        bad = sum(1 for s in spans if s.error or int(s.attrs.get("http.response.status_code", 0)) >= 500)
        return bad / len(spans) if spans else 0.0

    def cpu(self, endpoint):
        return _median([s.attrs["rootcause.cpu_ms"] for s in self.requests[endpoint]
                        if "rootcause.cpu_ms" in s.attrs])

    def lines(self, endpoint):
        """What each query line does in a typical request of this endpoint."""
        found = defaultdict(list)
        for r in self.requests[endpoint]:
            for line, spans in self.queries.get((r.trace_id, r.span_id), {}).items():
                found[line].append((r, spans))
        return {line: LineWork(uses, len(self.requests[endpoint])) for line, uses in found.items()}


class LineWork:
    """calls, rows, ... describe a request that reaches this line. The share_*
    numbers are averages over ALL requests of the endpoint, and growth is judged
    on those: a few bad requests in the healthy period can't then hide a fault,
    and a rare code path that was always heavy isn't mistaken for a new one."""

    def __init__(self, uses, requests):
        self.share_calls = sum(len(qs) for _, qs in uses) / requests
        self.share_rows = sum(q.attrs.get("db.response.returned_rows", 0) for _, qs in uses for q in qs) / requests
        ok = [(r, [q for q in qs if not q.error]) for r, qs in uses]
        self.calls = _median([len(qs) for _, qs in uses])
        self.rows = _median([sum(q.attrs.get("db.response.returned_rows", 0) for q in qs) for _, qs in ok])
        self.distinct = _median([len({q.attrs.get("rootcause.params_hash") for q in qs}) for _, qs in uses])
        self.db_ms = _median([sum(q.ms for q in qs) for _, qs in uses])
        self.response_bytes = _median([r.attrs.get("http.response.body.size", 0) for r, _ in uses])


def _find_symptoms(before, now):
    symptoms = []
    for endpoint, spans in now.requests.items():
        if len(spans) < MIN_REQUESTS or len(before.requests.get(endpoint, [])) < MIN_REQUESTS:
            continue
        p0, p1 = before.p95(endpoint), now.p95(endpoint)
        f0, f1 = before.failing(endpoint), now.failing(endpoint)
        m0, m1 = before.median(endpoint), now.median(endpoint)
        slower = any(b > a * SLOWER_RATIO and b - a > SLOWER_MS for a, b in ((p0, p1), (m0, m1)))
        if slower or f1 - f0 > FAILING_SHARE:
            symptoms.append(Symptom(*endpoint, p0, p1, f0, f1))
    return sorted(symptoms, key=lambda s: s.p95_now_ms - s.p95_before_ms, reverse=True)


def _suspect_lines(endpoint, before, now):
    """Query lines of this endpoint that do much more work per request than before."""
    old, new = before.lines(endpoint), now.lines(endpoint)
    # Compare by query, not line number, so an unrelated edit above it is fine.
    old_by_query = {(k[0], k[3]): v for k, v in old.items()}
    added = (now.median(endpoint) - before.median(endpoint)) * now.rate(endpoint)
    for (file, function, line, query), w in new.items():
        o = old_by_query.get((file, query))
        o_calls, o_rows = (o.share_calls, o.share_rows) if o else (0, 0)
        kind, evidence = None, []
        if w.calls >= MIN_CALLS and w.share_calls >= GROWTH * max(o_calls, 1):
            evidence.append(f"runs {w.calls:.0f} times per request (before: {o_calls:.0f} on average)")
            if w.distinct <= max(1, w.calls * 0.2):
                kind = "repeated_query"
                evidence.append(f"only {w.distinct:.0f} distinct set(s) of parameters, so the repeats add nothing")
            else:
                kind = "query_per_item"
                evidence.append(f"{w.distinct:.0f} different sets of parameters: one query per item, not one for all")
        elif (w.rows >= MIN_ROWS and w.share_rows >= GROWTH * max(o_rows, 1)
              and w.response_bytes / w.rows < MAX_BYTES_PER_ROW):
            kind = "over_fetch"
            evidence.append(f"fetches {w.rows:,.0f} rows per request (before: {o_rows:,.0f} on average)")
            evidence.append(f"but the response is only {w.response_bytes:,.0f} bytes, so most rows are thrown away")
        if not kind:
            continue
        c0, c1 = before.cpu(endpoint), now.cpu(endpoint)
        if c1 > c0 * 2 and c1 - c0 > 1:
            evidence.append(f"web server CPU per request: {c0:.1f} ms -> {c1:.1f} ms")
        evidence.append(f"time in this query per request: {w.db_ms:.0f} ms")
        yield Suspect(kind, *endpoint, file, line, function, query, max(added, 0.0), evidence)


def _slower_queries(endpoint, before, now):
    """Fallback: same work per request, but the database takes much longer."""
    old = {(k[0], k[3]): v for k, v in before.lines(endpoint).items()}
    for (file, function, line, query), w in now.lines(endpoint).items():
        o = old.get((file, query))
        if o and w.db_ms > o.db_ms * GROWTH and w.db_ms - o.db_ms > SLOWER_MS:
            yield Suspect("slower_query", *endpoint, file, line, function, query,
                          (w.db_ms - o.db_ms) * now.rate(endpoint),
                          [f"same query and similar row count, but {o.db_ms:.0f} ms -> {w.db_ms:.0f} ms",
                           "check its query plan, missing indexes and locks"])


def _reaches(calls_to, start, goal):
    todo, seen = [start], set()
    while todo:
        e = todo.pop()
        if e == goal:
            return True
        if e not in seen:
            seen.add(e)
            todo += calls_to.get(e, ())
    return False


def investigate(baseline_spans, incident_spans, baseline_seconds, incident_seconds):
    before, now = Period(baseline_spans, baseline_seconds), Period(incident_spans, incident_seconds)
    if not before.requests or not now.requests:
        return Verdict("unexplained", "Not enough data: one of the two periods has no requests.")
    symptoms = _find_symptoms(before, now)
    if not symptoms:
        return Verdict("healthy", "Nothing wrong: no endpoint got slower or started failing.")

    slow = [(s.service, s.endpoint) for s in symptoms]
    suspects = [x for e in slow for x in _suspect_lines(e, before, now)]
    total0 = sum(before.rate(e) for e in before.requests)
    total1 = sum(now.rate(e) for e in now.requests)
    if not suspects:
        if total1 > total0 * TRAFFIC_GROWTH:
            return Verdict("traffic", f"Traffic rose from {total0:.0f} to {total1:.0f} requests/s. "
                           "Each request does the same work as before, so no line of code is to blame.", symptoms)
        suspects = [x for e in slow for x in _slower_queries(e, before, now)]
    if not suspects:
        return Verdict("unexplained", "Endpoints got slower, but no query line does more work or runs slower.", symptoms)

    suspects.sort(key=lambda x: x.added_ms_per_second, reverse=True)
    top = suspects[0]
    cause = (top.service, top.endpoint)
    for s in symptoms:
        e = (s.service, s.endpoint)
        s.role = ("cause" if e == cause else
                  "waiting on cause" if _reaches(now.calls_to, e, cause) else "victim")
    return Verdict("cause_found", f"{len(symptoms)} slow endpoint(s), 1 likely cause: "
                   f"{top.file}:{top.line} in {top.function}()", symptoms, suspects)
