"""Simulated shoppers. Requests start on a fixed schedule, like real traffic:
a slow site doesn't make shoppers arrive more slowly."""
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from shop.data import CUSTOMERS, ORDERS_EACH, PRODUCTS

from .stack import opener


def _url(rng):
    pick = rng.random()
    if pick < 0.3:
        return "http://127.0.0.1:8080/"
    if pick < 0.6:
        return f"http://127.0.0.1:8080/product/{rng.randint(1, PRODUCTS)}"
    if pick < 0.85:
        return f"http://127.0.0.1:8080/account/{rng.randint(1, CUSTOMERS)}"
    return f"http://127.0.0.1:8082/orders/{rng.randint(1, CUSTOMERS * ORDERS_EACH)}"


def _visit(url):
    try:
        opener.open(url, timeout=6).read()
    except OSError:
        pass   # slow or failing pages are the point of the exercise


class Load:
    def __init__(self, per_second, seed=1):
        self.per_second, self.rng = per_second, random.Random(seed)
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        with ThreadPoolExecutor(64) as workers:
            due = time.monotonic()
            while not self.stopping.is_set():
                workers.submit(_visit, _url(self.rng))
                due += 1 / self.per_second
                time.sleep(max(0, due - time.monotonic()))
            workers.shutdown(cancel_futures=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stopping.set()
        self.thread.join()
