"""Four small services: web -> catalog, orders, reviews -> PostgreSQL.

Run one with SERVICE=web|catalog|orders|reviews. Each back-end service has one
handler with a fault that can be switched on while it runs:

  catalog  repeated_query   the same settings lookup, once per product
  orders   query_per_item   one query per order instead of a single JOIN
  reviews  over_fetch       loads every review, then filters in Python

The comments marked FAULT are read by the scorecard to know the right answer.
The investigator never sees this file's source.
"""
import os
import time

import psycopg
import requests
from flask import Flask, jsonify, request
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from rootcause import probe

SERVICE = os.environ["SERVICE"]
PORTS = {"web": 8080, "catalog": 8081, "orders": 8082, "reviews": 8083}
app = Flask(__name__)
faults = set()
pool = None
http = requests.Session()
http.trust_env = False


class RemoteCursor(psycopg.Cursor):
    """A real database is a network round trip away; here it is on the same
    machine, so add the 1 ms back. Without it, chatty code looks free."""
    def execute(self, *args, **kwargs):
        time.sleep(0.001)
        return super().execute(*args, **kwargs)


def fetch(service, path):
    r = http.get(f"http://127.0.0.1:{PORTS[service]}{path}", timeout=5)
    r.raise_for_status()
    return r.json()


if SERVICE == "web":
    @app.get("/")
    def home():
        return jsonify(top=fetch("catalog", "/products/top"), latest=fetch("reviews", "/reviews/latest"))

    @app.get("/product/<int:product_id>")
    def product_page(product_id):
        return jsonify(product=fetch("catalog", f"/products/{product_id}"),
                       rating=fetch("reviews", f"/products/{product_id}/rating"))

    @app.get("/account/<int:customer_id>")
    def account_page(customer_id):
        return jsonify(orders=fetch("orders", f"/customers/{customer_id}/orders"))

if SERVICE == "catalog":
    @app.get("/products/top")
    def top_products():
        with pool.connection() as db:
            products = db.execute("SELECT id, name, price_cents FROM products ORDER BY sold DESC LIMIT 100").fetchall()
            if "repeated_query" in faults:
                for p in products:
                    p["currency"] = db.execute("SELECT value FROM settings WHERE key = %s", ("currency",)).fetchone()["value"]  # FAULT repeated_query
            else:
                currency = db.execute("SELECT value FROM settings WHERE key = %s", ("currency",)).fetchone()["value"]
                for p in products:
                    p["currency"] = currency
        return jsonify(products)

    @app.get("/products/<int:product_id>")
    def one_product(product_id):
        with pool.connection() as db:
            return jsonify(db.execute("SELECT id, name, price_cents FROM products WHERE id = %s", (product_id,)).fetchone())

if SERVICE == "orders":
    @app.get("/customers/<int:customer_id>/orders")
    def customer_orders(customer_id):
        with pool.connection() as db:
            if "query_per_item" in faults:
                orders = db.execute("SELECT id, day FROM orders WHERE customer_id = %s", (customer_id,)).fetchall()
                for o in orders:
                    o["items"] = db.execute("SELECT product_id, quantity FROM order_items WHERE order_id = %s", (o["id"],)).fetchall()  # FAULT query_per_item
            else:
                rows = db.execute(
                    "SELECT o.id, o.day, i.product_id, i.quantity FROM orders o"
                    " JOIN order_items i ON i.order_id = o.id WHERE o.customer_id = %s", (customer_id,)).fetchall()
                by_id = {}
                for r in rows:
                    order = by_id.setdefault(r["id"], {"id": r["id"], "day": r["day"], "items": []})
                    order["items"].append({"product_id": r["product_id"], "quantity": r["quantity"]})
                orders = list(by_id.values())
        return jsonify(orders)

    @app.get("/orders/<int:order_id>")
    def one_order(order_id):
        with pool.connection() as db:
            return jsonify(db.execute("SELECT id, customer_id, day FROM orders WHERE id = %s", (order_id,)).fetchone())

if SERVICE == "reviews":
    @app.get("/products/<int:product_id>/rating")
    def rating(product_id):
        with pool.connection() as db:
            if "over_fetch" in faults:
                everything = db.execute("SELECT * FROM reviews").fetchall()  # FAULT over_fetch
                stars = [r["stars"] for r in everything if r["product_id"] == product_id]
                return jsonify(count=len(stars), average=sum(stars) / len(stars))
            r = db.execute("SELECT count(*) AS n, avg(stars)::float AS average FROM reviews WHERE product_id = %s",
                           (product_id,)).fetchone()
            return jsonify(count=r["n"], average=r["average"])

    @app.get("/reviews/latest")
    def latest_reviews():
        with pool.connection() as db:
            return jsonify(db.execute("SELECT id, product_id, stars, body FROM reviews ORDER BY id DESC LIMIT 5").fetchall())


@app.get("/healthz")
def healthz():
    return "ok"


@app.post("/faults")
def set_faults():
    """Replace the set of active faults. For the local demo only."""
    faults.clear()
    faults.update(request.get_json())
    return jsonify(sorted(faults))


if __name__ == "__main__":
    probe.install(app, SERVICE)
    if SERVICE != "web":
        pool = ConnectionPool(os.environ["DATABASE_URL"], min_size=2, max_size=5, timeout=3, open=True,
                              kwargs={"autocommit": True, "row_factory": dict_row,
                                      "cursor_factory": probe.traced(RemoteCursor)})
    app.run(host="127.0.0.1", port=PORTS[SERVICE], threaded=True)
