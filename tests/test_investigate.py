import itertools
import unittest

from rootcause.investigate import fingerprint, investigate
from rootcause.store import Span

ids = itertools.count(1)
MS = 1_000_000


def request(route, ms, queries=(), service="api", parent=None, cpu=1.0, size=2000, status=200, method="GET"):
    """One server span plus its query spans. queries: (line, sql, calls, distinct, rows, ms)."""
    trace = parent.trace_id if parent else f"t{next(ids)}"
    s = Span(trace, f"s{next(ids)}", parent.span_id if parent else "", service, route, "server", 0, int(ms * MS), "",
             {"http.route": route, "http.request.method": method, "rootcause.cpu_ms": cpu,
              "http.response.body.size": size, "http.response.status_code": status})
    out = [s]
    for line, sql, calls, distinct, rows, each_ms in queries:
        out += [Span(trace, f"s{next(ids)}", s.span_id, service, "db.query", "client", 0, int(each_ms * MS), "",
                     {"db.query.text": sql, "code.file.path": "app.py", "code.line.number": line,
                      "code.function.name": "f", "db.response.returned_rows": rows,
                      "rootcause.params_hash": str(n % distinct)}) for n in range(calls)]
    return out


def many(n, *args, **kwargs):
    return [s for _ in range(n) for s in request(*args, **kwargs)]


def check(before, now, now_seconds=10):
    return investigate(before, now, 10, now_seconds)


ONE = (10, "SELECT a FROM t WHERE id = %s", 1, 1, 1, 1)


class Investigate(unittest.TestCase):
    def test_nothing_changed(self):
        self.assertEqual(check(many(20, "/a", 10, [ONE]), many(20, "/a", 11, [ONE])).status, "healthy")

    def test_repeated_query(self):
        v = check(many(20, "/a", 10, [ONE]), many(20, "/a", 200, [(12, ONE[1], 50, 1, 1, 3)]))
        self.assertEqual((v.suspects[0].kind, v.suspects[0].line), ("repeated_query", 12))

    def test_query_per_item(self):
        v = check(many(20, "/a", 10, [ONE]), many(20, "/a", 200, [ONE, (12, "SELECT b FROM u WHERE id = %s", 50, 50, 3, 3)]))
        self.assertEqual((v.suspects[0].kind, v.suspects[0].line), ("query_per_item", 12))

    def test_over_fetch(self):
        v = check(many(20, "/a", 10, [ONE]), many(20, "/a", 200, [(12, "SELECT * FROM t", 1, 1, 50_000, 20)], size=40))
        self.assertEqual(v.suspects[0].kind, "over_fetch")

    def test_large_export_is_not_over_fetch(self):
        """Many rows are fine when they are really sent to the user."""
        v = check(many(20, "/a", 10, [ONE]),
                  many(20, "/a", 200, [(12, "SELECT * FROM t", 1, 1, 50_000, 20)], size=5_000_000))
        self.assertEqual(v.status, "unexplained")

    def test_old_habit_is_not_blamed(self):
        """An endpoint that always ran 50 queries didn't cause today's incident."""
        habit = (5, "SELECT c FROM w WHERE id = %s", 50, 50, 1, 1)
        v = check(many(20, "/old", 60, [habit]) + many(20, "/new", 10, [ONE]),
                  many(20, "/old", 300, [habit]) + many(20, "/new", 200, [(12, ONE[1], 40, 1, 1, 3)]))
        self.assertEqual([s.line for s in v.suspects], [12])
        self.assertEqual({s.endpoint: s.role for s in v.symptoms}, {"GET /old": "victim", "GET /new": "cause"})

    def test_failing_victim_is_not_the_cause(self):
        v = check(many(20, "/a", 10, [ONE]) + many(20, "/b", 10, [ONE]),
                  many(20, "/a", 900, [ONE], status=500)
                  + many(20, "/b", 400, [(12, "SELECT * FROM t", 1, 1, 50_000, 20)], size=40))
        self.assertEqual(v.suspects[0].endpoint, "GET /b")
        self.assertEqual({s.endpoint: s.role for s in v.symptoms}["GET /a"], "victim")

    def test_caller_is_waiting_on_cause(self):
        def pair(ms, queries):
            top = request("/page", ms + 5, service="web")
            return top + request("/a", ms, queries, parent=top[0])
        v = check([s for _ in range(20) for s in pair(10, [ONE])],
                  [s for _ in range(20) for s in pair(200, [(12, ONE[1], 50, 1, 1, 3)])])
        self.assertEqual({s.service: s.role for s in v.symptoms}, {"web": "waiting on cause", "api": "cause"})

    def test_traffic_spike_blames_no_code(self):
        v = check(many(20, "/a", 10, [ONE]), many(100, "/a", 200, [ONE]))
        self.assertEqual((v.status, v.suspects), ("traffic", []))

    def test_slower_database(self):
        v = check(many(20, "/a", 10, [ONE]), many(20, "/a", 300, [(*ONE[:5], 280)]))
        self.assertEqual(v.suspects[0].kind, "slower_query")

    def test_moved_line_is_the_same_query(self):
        q = "SELECT c FROM w WHERE id = %s"
        v = check(many(20, "/a", 10, [(5, q, 20, 20, 1, 1)]), many(20, "/a", 100, [(9, q, 20, 20, 1, 1)]))
        self.assertEqual(v.status, "unexplained")

    def test_fault_leaking_into_the_healthy_period(self):
        bad = (12, "SELECT * FROM t", 1, 1, 50_000, 20)
        v = check(many(19, "/a", 10, [ONE]) + many(1, "/a", 200, [bad], size=40), many(20, "/a", 300, [(*bad[:5], 200)], size=40))
        self.assertEqual(v.suspects[0].kind, "over_fetch")

    def test_rare_heavy_path_is_not_new(self):
        rare = (12, "SELECT b FROM u WHERE id = %s", 50, 50, 1, 1)
        mix = lambda ms: many(18, "/a", ms, [ONE]) + many(2, "/a", ms, [rare])
        self.assertEqual(check(mix(10), mix(200)).status, "unexplained")

    def test_no_data(self):
        self.assertEqual(check([], many(20, "/a", 10)).status, "unexplained")

    def test_fingerprint(self):
        self.assertEqual(fingerprint("SELECT *\n FROM t WHERE a = 'x''y' AND b = 12"), "SELECT * FROM t WHERE a = ? AND b = ?")


if __name__ == "__main__":
    unittest.main()
