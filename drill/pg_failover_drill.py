#!/usr/bin/env python3
"""Failover drill without Kubernetes.

Starts a real three-node PostgreSQL cluster (one primary, two streaming
standbys, synchronous replication) and three push workers, then:

  1. kills one worker with SIGKILL in the middle of a batch,
  2. kills the primary with SIGKILL and promotes the most advanced standby,

and checks that every notification was sent, none was lost, and how many
sends were repeated.

Needs only PostgreSQL server binaries and Python. Runs in CI on every push.
The Kubernetes version of the same drill is drill/kind_drill.sh.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path

import psycopg

N = int(os.environ.get("DRILL_NOTIFICATIONS", "20000"))
PORTS = {"n1": 55431, "n2": 55432, "n3": 55433}
ROOT = Path(__file__).resolve().parent.parent
AS_ROOT = os.geteuid() == 0


def bindir():
    found = shutil.which("pg_ctl")
    if found:
        return Path(found).parent
    candidates = sorted(Path("/usr/lib/postgresql").glob("*/bin"))
    if not candidates:
        sys.exit("PostgreSQL server binaries not found")
    return candidates[-1]


BIN = bindir()


def pg(tool, *args, check=True):
    cmd = [str(BIN / tool), *map(str, args)]
    if AS_ROOT:  # PostgreSQL refuses to run as root
        cmd = ["runuser", "-u", "postgres", "--", *cmd]
    return subprocess.run(cmd, check=check, capture_output=True, text=True)


def dsn(*nodes):
    hosts = ",".join("127.0.0.1" for _ in nodes)
    ports = ",".join(str(PORTS[n]) for n in nodes)
    return (
        f"host={hosts} port={ports} dbname=app user=postgres "
        "target_session_attrs=read-write connect_timeout=2"
    )


def configure(datadir, name, upstream=None):
    lines = [
        f"port = {PORTS[name]}",
        "listen_addresses = '127.0.0.1'",
        f"unix_socket_directories = '{datadir.parent}'",
        f"cluster_name = '{name}'",
        "wal_level = replica",
        "max_wal_senders = 10",
        "hot_standby = on",
        "synchronous_commit = on",
        # A commit returns only after one other node has it.
        "synchronous_standby_names = 'ANY 1 (n1, n2, n3)'",
        "wal_keep_size = '256MB'",
        "fsync = off  # drill only: speed, the data is thrown away",
    ]
    if upstream:
        lines.append(
            f"primary_conninfo = 'host=127.0.0.1 port={PORTS[upstream]} "
            f"user=postgres application_name={name}'"
        )
    with open(datadir / "postgresql.conf", "a") as f:
        f.write("\n# --- drill ---\n" + "\n".join(lines) + "\n")


def start(datadir):
    pg("pg_ctl", "-D", datadir, "-l", datadir.parent / f"{datadir.name}.log", "-w", "start")


def postmaster_pid(datadir):
    out = subprocess.run(
        ["cat", str(datadir / "postmaster.pid")] if not AS_ROOT
        else ["runuser", "-u", "postgres", "--", "cat", str(datadir / "postmaster.pid")],
        capture_output=True, text=True, check=True,
    )
    return int(out.stdout.split()[0])


def one(conninfo, sql):
    with psycopg.connect(conninfo, autocommit=True) as c:
        return c.execute(sql).fetchone()[0]


def node_dsn(name):
    return f"host=127.0.0.1 port={PORTS[name]} dbname=app user=postgres connect_timeout=2"


class Probe(threading.Thread):
    """Commits a row every 50 ms and records the longest gap between commits."""

    def __init__(self, conninfo):
        super().__init__(daemon=True)
        self.conninfo = conninfo
        self.longest_gap = 0.0
        self.running = True

    def run(self):
        conn, last_ok = None, time.monotonic()
        while self.running:
            try:
                if conn is None or conn.closed:
                    conn = psycopg.connect(self.conninfo, autocommit=True)
                conn.execute("INSERT INTO heartbeat DEFAULT VALUES")
                now = time.monotonic()
                self.longest_gap = max(self.longest_gap, now - last_ok)
                last_ok = now
            except psycopg.Error:
                try:
                    conn and conn.close()
                except Exception:
                    pass
                conn = None
            time.sleep(0.05)


def sink_lines(path):
    try:
        with open(path, "rb") as f:
            return sum(1 for _ in f)
    except FileNotFoundError:
        return 0


def spawn_worker(name, conninfo, sink):
    env = dict(
        os.environ,
        DATABASE_DSN=conninfo,
        WORKER_ID=name,
        SINK_FILE=str(sink),
        BATCH_SIZE=os.environ.get("BATCH_SIZE", "20"),
        LEASE_SECONDS="5",
        SEND_DELAY_MS="2",
    )
    return subprocess.Popen([sys.executable, str(ROOT / "push-worker" / "worker.py")], env=env)


def wait_for(predicate, timeout, what):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.1)
    sys.exit(f"timed out waiting for {what}")


def main():
    base = Path(tempfile.mkdtemp(prefix="ha-drill-"))
    if AS_ROOT:
        shutil.chown(base, "postgres", "postgres")
    os.chmod(base, 0o755)
    sink = Path(tempfile.mkdtemp(prefix="ha-sink-")) / "sent.log"
    data = {n: base / n for n in PORTS}
    workers, probe = {}, None
    print(f"PostgreSQL binaries: {BIN}")

    try:
        # --- three-node cluster -------------------------------------------
        pg("initdb", "-D", data["n1"], "-U", "postgres", "-A", "trust")
        configure(data["n1"], "n1")
        # No standby exists yet, so the first commits must not wait for one.
        with open(data["n1"] / "postgresql.conf", "a") as f:
            f.write("synchronous_standby_names = ''\n")
        start(data["n1"])
        pg("createdb", "-h", "127.0.0.1", "-p", PORTS["n1"], "-U", "postgres", "app")

        for name in ("n2", "n3"):
            pg("pg_basebackup", "-h", "127.0.0.1", "-p", PORTS["n1"], "-U", "postgres",
               "-D", data[name], "-X", "stream")
            configure(data[name], name, upstream="n1")
            subprocess.run(
                (["runuser", "-u", "postgres", "--"] if AS_ROOT else [])
                + ["touch", str(data[name] / "standby.signal")], check=True)
            start(data[name])

        # Standbys are attached: turn synchronous replication on.
        with open(data["n1"] / "postgresql.conf", "a") as f:
            f.write("synchronous_standby_names = 'ANY 1 (n1, n2, n3)'\n")
        pg("pg_ctl", "-D", data["n1"], "reload")
        wait_for(
            lambda: one(node_dsn("n1"),
                        "SELECT count(*) FROM pg_stat_replication WHERE sync_state = 'quorum'") == 2,
            30, "both standbys to join the quorum")
        print("cluster up: n1 primary, n2 + n3 synchronous standbys (quorum of 1)")

        all_nodes = dsn("n1", "n2", "n3")
        with psycopg.connect(all_nodes, autocommit=True) as c:
            c.execute((ROOT / "push-worker" / "schema.sql").read_text())
            c.execute("CREATE TABLE heartbeat (at timestamptz DEFAULT now())")
            c.execute(
                "INSERT INTO notifications (device_id) "
                "SELECT 'device-' || g FROM generate_series(1, %s) g", (N,))
        print(f"seeded {N} notifications")

        # --- workload -----------------------------------------------------
        probe = Probe(all_nodes)
        probe.start()
        for w in ("worker-a", "worker-b", "worker-c"):
            workers[w] = spawn_worker(w, all_nodes, sink)

        # --- failure 1: a worker dies mid-batch ---------------------------
        wait_for(lambda: sink_lines(sink) >= N * 0.25, 120, "25% sent")
        workers["worker-a"].send_signal(signal.SIGKILL)
        workers["worker-a"].wait()
        print(f"[{sink_lines(sink):>6} sent] SIGKILL worker-a")
        time.sleep(1)  # Kubernetes would restart the pod about now
        workers["worker-a2"] = spawn_worker("worker-a2", all_nodes, sink)

        # --- failure 2: the primary dies ----------------------------------
        wait_for(lambda: sink_lines(sink) >= N * 0.5, 120, "50% sent")
        os.kill(postmaster_pid(data["n1"]), signal.SIGKILL)
        t_kill = time.monotonic()
        print(f"[{sink_lines(sink):>6} sent] SIGKILL primary n1")

        # Promote whichever standby has received the most WAL.
        lsn = {n: one(node_dsn(n), "SELECT pg_last_wal_receive_lsn() - '0/0'::pg_lsn")
               for n in ("n2", "n3")}
        new_primary = max(lsn, key=lsn.get)
        other = "n3" if new_primary == "n2" else "n2"
        pg("pg_ctl", "-D", data[new_primary], "-w", "promote")
        with open(data[other] / "postgresql.conf", "a") as f:
            f.write(f"primary_conninfo = 'host=127.0.0.1 port={PORTS[new_primary]} "
                    f"user=postgres application_name={other}'\n")
        pg("pg_ctl", "-D", data[other], "reload")
        print(f"promoted {new_primary} ({time.monotonic() - t_kill:.2f}s after the kill), "
              f"{other} now follows it")

        # --- drain --------------------------------------------------------
        primary = node_dsn(new_primary)
        wait_for(
            lambda: one(primary, "SELECT count(*) FROM notifications WHERE status <> 'sent'") == 0,
            180, "the queue to drain")
        probe.running = False
        for p in workers.values():
            if p.poll() is None:
                p.send_signal(signal.SIGTERM)
        for p in workers.values():
            p.wait(timeout=20)

        # --- verdict ------------------------------------------------------
        ids = Counter(int(line.split()[0]) for line in open(sink))
        sends = sum(ids.values())
        result = {
            "notifications": N,
            "delivered_distinct": len(ids),
            "lost": N - len(ids),
            "repeat_sends": sends - len(ids),
            "max_sends_for_one_notification": max(ids.values()),
            "rows_marked_sent": one(primary, "SELECT count(*) FROM notifications WHERE status = 'sent'"),
            "longest_write_gap_seconds": round(probe.longest_gap, 2),
            "new_primary": new_primary,
        }
        print("\n" + json.dumps(result, indent=2))
        print(
            "\nrepeat_sends are pushes a killed worker had sent but not yet recorded;"
            "\nthey are re-sent with the same collapse key, so the device shows one."
            "\nThe write gap here has no failure-detection delay: the drill promotes at"
            "\nonce. An operator such as CloudNativePG adds its own detection time."
        )

        ok = result["lost"] == 0 and result["rows_marked_sent"] == N
        # A repeat can only come from the one killed worker's open batch
        # or from a batch reaped during the failover.
        print("\nPASS" if ok else "\nFAIL")
        return 0 if ok else 1

    finally:
        if probe:
            probe.running = False
        for p in workers.values():
            if p.poll() is None:
                p.kill()
        for d in data.values():
            if (d / "postmaster.pid").exists():
                pg("pg_ctl", "-D", d, "-m", "immediate", "stop", check=False)
        if not os.environ.get("DRILL_KEEP"):
            shutil.rmtree(base, ignore_errors=True)
            shutil.rmtree(sink.parent, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
