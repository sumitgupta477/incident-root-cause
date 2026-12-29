"""Starts and stops the demo on one machine: PostgreSQL, receiver, services."""
import glob
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUN = ROOT / "run"
PG_PORT = 54329
SERVICES = {"catalog": 8081, "orders": 8082, "reviews": 8083, "web": 8080}
# Unix sockets have a short path limit and PostgreSQL refuses to run as root,
# so its files live under /tmp, owned by an ordinary user.
PG_DIR = Path(f"/tmp/incident-root-cause-pg-{os.getuid()}")
URL = f"postgresql://shop@127.0.0.1:{PG_PORT}/postgres"
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _pg(tool):
    found = sorted(glob.glob(f"/usr/lib/postgresql/*/bin/{tool}"), key=lambda p: int(p.split("/")[4]))
    path = found[-1] if found else shutil.which(tool)
    if not path:
        raise SystemExit(f"PostgreSQL's {tool} was not found. Install PostgreSQL first.")
    return path


def _as_pg_user(*cmd):
    prefix = ["runuser", "-u", "postgres", "--"] if os.getuid() == 0 else []
    subprocess.run([*prefix, *cmd], check=True, stdout=subprocess.DEVNULL, cwd="/tmp")


def _wait(url, name, seconds=30):
    for _ in range(seconds * 5):
        try:
            return opener.open(url, timeout=1).read()
        except OSError:
            time.sleep(0.2)
    raise SystemExit(f"{name} did not start; see run/{name}.log")


def _start(name, *cmd, **env):
    with open(RUN / f"{name}.log", "w") as log:
        p = subprocess.Popen(cmd, cwd=ROOT, stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                             start_new_session=True, env={**os.environ, "NO_PROXY": "127.0.0.1", **env})
    (RUN / f"{name}.pid").write_text(str(p.pid))


def up():
    down()
    RUN.mkdir(exist_ok=True)
    for f in RUN.glob("telemetry.db*"):
        f.unlink()
    PG_DIR.mkdir(mode=0o700)
    if os.getuid() == 0:
        shutil.chown(PG_DIR, "postgres")
    _as_pg_user(_pg("initdb"), "-D", f"{PG_DIR}/data", "-U", "shop", "-A", "trust", "--no-sync")
    _as_pg_user(_pg("pg_ctl"), "-D", f"{PG_DIR}/data", "-w", "-l", f"{PG_DIR}/log", "-o",
                f"-p {PG_PORT} -k {PG_DIR} -c listen_addresses=127.0.0.1 -c fsync=off", "start")
    import psycopg

    from shop.data import SQL
    with psycopg.connect(URL, autocommit=True) as db:
        db.execute(SQL)
    _start("receiver", sys.executable, "-m", "rootcause", "serve")
    _wait("http://127.0.0.1:4318/healthz", "receiver")
    for name, port in SERVICES.items():
        _start(name, sys.executable, "-m", "shop.app", SERVICE=name, DATABASE_URL=URL,
               OTEL_SEMCONV_STABILITY_OPT_IN="http")
    for name, port in SERVICES.items():
        _wait(f"http://127.0.0.1:{port}/healthz", name)


def down():
    for f in RUN.glob("*.pid"):
        pid = int(f.read_text())
        try:
            # After a reboot this number may belong to some other program.
            if os.readlink(f"/proc/{pid}/cwd") == str(ROOT):
                os.killpg(pid, signal.SIGTERM)
        except OSError:
            pass
        f.unlink()
    if (PG_DIR / "data/postmaster.pid").exists():
        try:
            _as_pg_user(_pg("pg_ctl"), "-D", f"{PG_DIR}/data", "-m", "immediate", "-w", "stop")
        except subprocess.CalledProcessError:
            pass   # already stopped
    if PG_DIR.exists():
        shutil.rmtree(PG_DIR)


def set_faults(names):
    import json
    for port in SERVICES.values():
        opener.open(urllib.request.Request(
            f"http://127.0.0.1:{port}/faults", json.dumps(list(names)).encode(),
            {"Content-Type": "application/json"}), timeout=10).read()
