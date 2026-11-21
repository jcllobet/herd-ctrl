import argparse
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

EVENTS = [line for line in (Path(__file__).with_name("mock-events.jsonl")).read_text().splitlines() if line]


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if not self.path.startswith("/v1/events"):
            self.send_error(404)
            return
        after = self.headers.get("Last-Event-ID")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        start = 0
        if after:
            ids = [line.split('"id": "', 1)[1].split('"', 1)[0] for line in EVENTS]
            start = ids.index(after) + 1 if after in ids else 0
        try:
            for line in EVENTS[start:]:
                event_id = line.split('"id": "', 1)[1].split('"', 1)[0]
                self.wfile.write(f"id: {event_id}\ndata: {line}\n\n".encode())
                self.wfile.flush()
                time.sleep(self.server.gap)
            while True:
                self.wfile.write(b": ping\n\n")
                self.wfile.flush()
                time.sleep(15)
        except (BrokenPipeError, ConnectionResetError):
            pass


def main():
    parser = argparse.ArgumentParser(description="Serve the Pastor mock event feed over SSE.")
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--gap", type=float, default=0.5, help="seconds between events")
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.gap = args.gap
    print(f"http://127.0.0.1:{args.port}/v1/events", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
