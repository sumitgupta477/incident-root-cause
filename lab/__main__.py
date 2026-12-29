"""python -m lab up | down | fault NAME... | load | scorecard"""
import argparse
import sys
import time

from . import stack


def main():
    p = argparse.ArgumentParser(prog="lab")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("up", help="start PostgreSQL, the receiver and the shop")
    sub.add_parser("down", help="stop everything and delete the demo database")
    f = sub.add_parser("fault", help="switch faults on; no names switches all off")
    f.add_argument("names", nargs="*", choices=["repeated_query", "query_per_item", "over_fetch", []])
    lo = sub.add_parser("load", help="simulate shoppers until Ctrl-C")
    lo.add_argument("--rate", type=float, default=25)
    s = sub.add_parser("scorecard", help="run every scenario and check the answers")
    s.add_argument("--seconds", type=float, default=15)
    s.add_argument("--rounds", type=int, default=1)
    a = p.parse_args()
    if a.cmd == "up":
        stack.up()
        print("Shop: http://localhost:8080")
    elif a.cmd == "down":
        stack.down()
    elif a.cmd == "fault":
        stack.set_faults(a.names)
        print("Active faults:", ", ".join(a.names) or "none")
    elif a.cmd == "load":
        from .load import Load
        with Load(a.rate):
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                pass
    else:
        from .scorecard import run
        sys.exit(0 if run(a.seconds, a.rounds) else 1)


if __name__ == "__main__":
    main()
