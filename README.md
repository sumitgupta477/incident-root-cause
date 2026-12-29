# incident-root-cause

Finds the line of code behind a slow website.

When pages get stuck, web servers hit 100% CPU and SQL queries pile up, many things look broken at once. Most of them are victims. This tool compares an incident with a healthy period and names the likely cause: the endpoint, the query and the line of code that runs it, with the evidence. It uses fixed rules, not machine learning.

```
4 slow endpoint(s), 1 likely cause: shop/app.py:109 in rating()

LIKELY CAUSE  over_fetch
  service   reviews
  endpoint  GET /products/<int:product_id>/rating
  code      shop/app.py:109 in rating()
  query     SELECT * FROM reviews
  evidence
    - fetches 100,000 rows per request (before: 0 on average)
    - but the response is only 28 bytes, so most rows are thrown away
    - web server CPU per request: 0.5 ms -> 59.5 ms
  fix       Filter, limit or aggregate in SQL instead of in the application.
```

## How it decides

1. **Symptoms:** which endpoints got slower or started failing.
2. **Work per request:** queries run, rows fetched and CPU used by *one* request, now and before.
3. **Cause:** a slow endpoint doing the same work as before is a victim. A line doing much more work per request is a suspect.
4. **Evidence:** the numbers behind the verdict.

| Verdict | Meaning |
|---|---|
| `repeated_query` | The same query, with the same parameters, many times in one request |
| `query_per_item` | One query per item where one query for all would do |
| `over_fetch` | Thousands of rows loaded, almost none sent to the user |
| `slower_query` | Same work, slower database: check plans, indexes and locks |
| traffic | More requests, each doing the same work: no code to blame |
| healthy / unexplained | Nothing is wrong, or the rules can't explain it |

## Try it

Needs Linux, Python 3.12 or later and PostgreSQL's server programs. No Docker, and no internet after `pip install`.

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

python -m lab up                    # PostgreSQL, trace receiver and a four-service demo shop
python -m lab scorecard             # breaks the shop in known ways and checks every answer
python -m lab down
```

To drive it by hand, run `python -m lab load` in a second terminal, wait 30 seconds, then:

```bash
python -m lab fault over_fetch      # or repeated_query, query_per_item; no name = all off
sleep 15
python -m rootcause investigate --last 12 --baseline 15 --gap 5
```

Tests: `python -m unittest`

## Layout

| Folder | What it is |
|---|---|
| [`rootcause/`](rootcause/) | The tool: `probe.py` (imported by an app), `receiver.py` (OTLP/HTTP), `store.py` (SQLite), `investigate.py` (the rules) |
| [`shop/`](shop/) | Demo shop with switchable faults and made-up data |
| [`lab/`](lab/) | Runs the stack, simulates shoppers, scores the investigator |

The scorecard reads the right answers from `# FAULT` comments in the shop. The investigator only sees recorded traces.

## Known limits

- It reads traces only, not logs or metrics.
- The probe supports Flask with psycopg 3. Spans from other OpenTelemetry apps are accepted, but without the probe's extra fields it can't name lines or detect discarded rows.
- You choose the healthy and incident periods; it doesn't detect incidents by itself. If many bad requests are in the healthy period, it can miss the cause.
- It has been scored on one fault at a time, in one demo app, written alongside it. It hasn't been tested on faults it wasn't designed for.
- Thresholds are fixed numbers at the top of `investigate.py`.

Built with AI assistance (Claude).
