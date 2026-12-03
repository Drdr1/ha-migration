"""Mock push provider for the Kubernetes drill: POST / records a send,
GET /stats reports totals. Runs outside the database on purpose."""

import json
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

seen = Counter()
lock = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
        with lock:
            for line in body.splitlines():
                if line.strip():
                    seen[line.split()[0]] += 1
        self.send_response(204)
        self.end_headers()

    def do_GET(self):
        with lock:
            total = sum(seen.values())
            stats = {
                "sends": total,
                "distinct": len(seen),
                "repeat_sends": total - len(seen),
            }
        data = json.dumps(stats).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
