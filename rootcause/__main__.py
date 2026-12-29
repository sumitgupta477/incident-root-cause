"""python -m rootcause serve | investigate"""
import argparse
import json
import time

from .investigate import investigate
from .store import Store

ADVICE = {
    "repeated_query": "Run it once and reuse the result.",
    "query_per_item": "Fetch all items in one query (a JOIN, or WHERE id = ANY(...)).",
    "over_fetch": "Filter, limit or aggregate in SQL instead of in the application.",
    "slower_query": "Check the query plan, indexes and locks.",
}


def show(v):
    print(v.summary)
    if v.suspects:
        top = v.suspects[0]
        print(f"\nLIKELY CAUSE  {top.kind}\n  service   {top.service}\n  endpoint  {top.endpoint}"
              f"\n  code      {top.file}:{top.line} in {top.function}()\n  query     {top.query}")
        print("  evidence")
        for e in top.evidence:
            print(f"    - {e}")
        print(f"  fix       {ADVICE[top.kind]}")
        for other in v.suspects[1:4]:
            print(f"  also      {other.kind} at {other.file}:{other.line}")
    if v.symptoms:
        print("\nSYMPTOMS (p95)")
        for s in v.symptoms:
            fail = f", {s.failing_now:.0%} failing" if s.failing_now > s.failing_before else ""
            role = f"  [{s.role}]" if v.suspects else ""
            print(f"  {s.service} {s.endpoint}: {s.p95_before_ms:.0f} ms -> {s.p95_now_ms:.0f} ms{fail}{role}")


def main():
    p = argparse.ArgumentParser(prog="rootcause")
    p.add_argument("--db", default="run/telemetry.db")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="receive traces over OTLP/HTTP")
    s.add_argument("--port", type=int, default=4318)
    i = sub.add_parser("investigate", help="explain the last few seconds")
    i.add_argument("--last", type=float, default=15, help="length of the incident, in seconds")
    i.add_argument("--baseline", type=float, default=15, help="length of the healthy period to compare with")
    i.add_argument("--gap", type=float, default=0, help="seconds to skip between the two periods")
    i.add_argument("--json", action="store_true")
    args = p.parse_args()

    if args.cmd == "serve":
        from .receiver import make_server
        print(f"Receiving traces on http://127.0.0.1:{args.port}/v1/traces", flush=True)
        make_server(args.db, port=args.port).serve_forever()
        return
    store, now = Store(args.db), time.time_ns()
    start = now - int(args.last * 1e9)
    base_end = start - int(args.gap * 1e9)
    base_start = base_end - int(args.baseline * 1e9)
    v = investigate(store.between(base_start, base_end), store.between(start, now), args.baseline, args.last)
    print(json.dumps(v.to_dict(), indent=2)) if args.json else show(v)


if __name__ == "__main__":
    main()
