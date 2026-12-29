"""Break the shop in known ways and check what the investigator says.

The right answer comes from the "# FAULT <name>" comments in shop/app.py. The
investigator only gets the recorded traces of two time windows.
"""
import json
import re
import time

from rootcause.investigate import investigate
from rootcause.store import Store

from . import stack
from .load import Load

NORMAL, BUSY, SPIKE = 25, 60, 100     # requests per second
ENDPOINTS = {"repeated_query": ("catalog", "GET /products/top"),
             "query_per_item": ("orders", "GET /customers/<int:customer_id>/orders"),
             "over_fetch": ("reviews", "GET /products/<int:product_id>/rating")}


# "overload" is over_fetch on a busy day: the reviews service hits 100% CPU, so
# its innocent endpoints take seconds as well and the real cause is easy to miss.
SCENARIOS = {"healthy": (NORMAL, None), "repeated_query": (NORMAL, "repeated_query"),
             "query_per_item": (NORMAL, "query_per_item"), "over_fetch": (NORMAL, "over_fetch"),
             "overload": (BUSY, "over_fetch"), "traffic_spike": (NORMAL, None)}


def true_lines():
    lines = (stack.ROOT / "shop/app.py").read_text().splitlines()
    return {m[1]: n for n, text in enumerate(lines, 1) if (m := re.search(r"# FAULT (\w+)", text))}


def judge(name, v, lines):
    fault = SCENARIOS[name][1]
    if fault:
        if not v.suspects:
            return False, f"expected {fault}, got: {v.summary}"
        t = v.suspects[0]
        ok = (t.kind, t.service, t.endpoint, t.file, t.line) == (fault, *ENDPOINTS[fault], "shop/app.py", lines[fault])
        return ok, f"{t.kind} at {t.file}:{t.line} ({t.service} {t.endpoint}); {len(v.symptoms)} symptoms"
    # Neither a quiet period nor a traffic spike is a bug, so no line of code
    # may be blamed. If the shop absorbs the spike, "healthy" is right too.
    allowed = {"healthy": {"healthy"}, "traffic_spike": {"traffic", "healthy"}}[name]
    return v.status in allowed and not v.suspects, f"{v.status}: {v.summary}"


def run(seconds=15, rounds=1):
    lines, results = true_lines(), []
    store = Store(stack.RUN / "telemetry.db")
    with Load(NORMAL):
        time.sleep(5)      # let caches and connections warm up
    for n in range(rounds):
        for name, (rate, fault) in SCENARIOS.items():
            stack.set_faults([])
            time.sleep(3)
            t0 = time.time_ns()
            with Load(rate, seed=n * 100 + 1):
                time.sleep(seconds)
                t1 = time.time_ns()
                if fault:
                    stack.set_faults([fault])
                if name != "traffic_spike":
                    time.sleep(seconds)
            if name == "traffic_spike":
                with Load(SPIKE, seed=n * 100 + 2):
                    time.sleep(seconds)
            t2 = time.time_ns()
            stack.set_faults([])
            time.sleep(8)  # let slow requests finish and the last spans arrive
            v = investigate(store.between(t0, t1), store.between(t1, t2), (t1 - t0) / 1e9, (t2 - t1) / 1e9)
            ok, detail = judge(name, v, lines)
            results.append({"round": n + 1, "scenario": name, "correct": ok, "detail": detail, "verdict": v.to_dict()})
            print(f"{'PASS' if ok else 'FAIL'}  {name:15} {detail}", flush=True)
    stack.set_faults([])
    right = sum(r["correct"] for r in results)
    print(f"\n{right}/{len(results)} correct. Full verdicts: run/scorecard.json")
    (stack.RUN / "scorecard.json").write_text(json.dumps(results, indent=2))
    return right == len(results)
