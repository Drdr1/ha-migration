"""Push worker that is safe to run as several replicas.

How duplicates are prevented:

1. Claim.  A worker claims a batch with SELECT ... FOR UPDATE SKIP LOCKED and
   marks it 'sending' in the same transaction.  Two replicas can never claim
   the same row, and with synchronous replication a committed claim survives
   the loss of the primary.
2. Send.   Each push carries the notification id as its collapse key
   (apns-collapse-id on APNs, collapse_key on FCM), so the provider replaces
   a repeat instead of showing it twice.
3. Ack.    The row is marked 'sent'.  If the database goes away between send
   and ack, the worker keeps the ack in memory and retries it after it
   reconnects.  It does not send again.
4. Reap.   A claim older than LEASE_SECONDS belongs to a worker that died.
   It is put back in the queue.  This is the only path that can repeat a
   send, and step 2 covers it.
"""

import os
import signal
import socket
import sys
import time
import urllib.request

import psycopg

DSN = os.environ.get("DATABASE_DSN", "")  # empty: libpq reads PG* variables
WORKER_ID = os.environ.get("WORKER_ID") or f"{socket.gethostname()}-{os.getpid()}"
BATCH = int(os.environ.get("BATCH_SIZE", "20"))
LEASE_SECONDS = int(os.environ.get("LEASE_SECONDS", "10"))
SINK_FILE = os.environ.get("SINK_FILE")
SINK_URL = os.environ.get("SINK_URL")
# Simulated provider latency, used by the drills to stretch the run.
SEND_DELAY = float(os.environ.get("SEND_DELAY_MS", "0")) / 1000

CLAIM = """
WITH picked AS (
    SELECT id FROM notifications
    WHERE status = 'pending'
    ORDER BY id
    FOR UPDATE SKIP LOCKED
    LIMIT %(batch)s
)
UPDATE notifications n
SET status = 'sending', claimed_by = %(me)s, claimed_at = now(),
    attempts = attempts + 1
FROM picked
WHERE n.id = picked.id
RETURNING n.id, n.device_id
"""

ACK = """
UPDATE notifications SET status = 'sent', sent_at = now()
WHERE id = ANY(%(ids)s) AND status = 'sending' AND claimed_by = %(me)s
"""

REAP = """
UPDATE notifications SET status = 'pending', claimed_by = NULL
WHERE status = 'sending'
  AND claimed_at < now() - make_interval(secs => %(lease)s)
"""

stopping = False


def _stop(*_):
    global stopping
    stopping = True


class Sink:
    """Stands in for APNs/FCM. Every send is recorded outside the database."""

    def __init__(self):
        self.fd = None
        if SINK_FILE:
            # O_APPEND writes reach the kernel at once, so a killed worker
            # cannot lose the record of a push it already sent.
            self.fd = os.open(SINK_FILE, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)

    def send(self, notification_id, device_id):
        line = f"{notification_id} {device_id} {WORKER_ID}\n".encode()
        if self.fd is not None:
            os.write(self.fd, line)
        elif SINK_URL:
            req = urllib.request.Request(SINK_URL, data=line, method="POST")
            urllib.request.urlopen(req, timeout=5).read()
        else:
            sys.stdout.write(line.decode())


def connect():
    # With several hosts in the DSN and target_session_attrs=read-write,
    # libpq itself finds whichever node is the primary after a failover.
    return psycopg.connect(DSN, autocommit=True, connect_timeout=2)


def run():
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    sink = Sink()
    unacked = []  # sent to the provider, not yet marked 'sent'
    conn = None
    last_reap = 0.0

    while not stopping or unacked:
        try:
            if conn is None or conn.closed:
                conn = connect()

            if unacked:
                conn.execute(ACK, {"ids": unacked, "me": WORKER_ID})
                unacked = []
            if stopping:
                break

            if time.monotonic() - last_reap > LEASE_SECONDS / 2:
                conn.execute(REAP, {"lease": LEASE_SECONDS})
                last_reap = time.monotonic()

            rows = conn.execute(CLAIM, {"batch": BATCH, "me": WORKER_ID}).fetchall()
            if not rows:
                time.sleep(0.2)
                continue

            for notification_id, device_id in rows:
                if SEND_DELAY:
                    time.sleep(SEND_DELAY)
                sink.send(notification_id, device_id)
                unacked.append(notification_id)

        except (psycopg.OperationalError, psycopg.InterfaceError):
            # Primary gone or connection cut. Keep unacked, reconnect, retry.
            try:
                if conn is not None:
                    conn.close()
            except Exception:
                pass
            conn = None
            time.sleep(0.2)

    if conn is not None and not conn.closed:
        conn.close()


if __name__ == "__main__":
    run()
