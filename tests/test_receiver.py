import gzip
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from rootcause.receiver import make_server
from rootcause.store import Store

opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Receiver(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.db = str(Path(self.dir.name) / "t.db")
        self.server = make_server(self.db, port=0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.dir.cleanup()

    def post(self, body, **headers):
        url = f"http://127.0.0.1:{self.server.server_port}/v1/traces"
        return opener.open(urllib.request.Request(url, body, headers)).status

    def test_round_trip(self):
        r = ExportTraceServiceRequest()
        rs = r.resource_spans.add()
        rs.resource.attributes.add(key="service.name").value.string_value = "api"
        s = rs.scope_spans.add().spans.add(trace_id=b"\1" * 16, span_id=b"\2" * 8, name="GET /", kind=2,
                                           start_time_unix_nano=5_000_000, end_time_unix_nano=9_000_000)
        s.status.code = 2
        s.events.add(name="exception").attributes.add(key="exception.type").value.string_value = "QueryCanceled"
        self.assertEqual(self.post(gzip.compress(r.SerializeToString()), **{"Content-Encoding": "gzip"}), 200)
        [got] = Store(self.db).between(0, 10_000_000)
        self.assertEqual((got.service, got.kind, got.ms, got.error, got.parent_id), ("api", "server", 4.0, "QueryCanceled", ""))

    def test_rejects_garbage(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.post(b"\xff\xff\xff")
        self.assertEqual(e.exception.code, 400)


class Independence(unittest.TestCase):
    def test_investigator_does_not_know_the_demo(self):
        root = Path(__file__).parent.parent / "rootcause"
        for name in ("investigate.py", "store.py", "receiver.py"):
            text = (root / name).read_text()
            for word in ("import shop", "from shop", "from lab", "catalog", "reviews"):
                self.assertNotIn(word, text, name)


if __name__ == "__main__":
    unittest.main()
