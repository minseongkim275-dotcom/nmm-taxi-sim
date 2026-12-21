"""Local street viewer. Only an explicit same-origin POST can start SUMO."""

import gzip
import json
import shutil
from functools import lru_cache
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
from threading import Lock
from urllib.parse import urlsplit

from .replay import MAX_PEOPLE, ROOT, SCENARIOS, STREET, build_replay

PORT = 8000
RUNNING = Lock()


def options(enabled):
    config = json.loads((STREET / "demand/options.json").read_bytes())
    if enabled:
        config["max"] = MAX_PEOPLE
    return config


def local_request(host, origin):
    return host in (f"127.0.0.1:{PORT}", f"localhost:{PORT}") and origin == f"http://{host}"


def parse_request(body):
    data = json.loads(body)
    if not isinstance(data, dict) or set(data) != {"policy", "people"}:
        raise ValueError("Expected policy and people")
    policy, people = data["policy"], data["people"]
    if not isinstance(policy, str) or policy not in SCENARIOS:
        raise ValueError("Unknown scenario")
    if type(people) is not int or not 1 <= people <= MAX_PEOPLE:
        raise ValueError("Invalid passenger count")
    return policy, people


@lru_cache(maxsize=6)
def replay_bytes(policy, people):
    clip = build_replay(policy, people)
    encoded = json.dumps(clip, separators=(",", ":"), allow_nan=False).encode()
    return gzip.compress(encoded, compresslevel=2)


class Viewer(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def reply(self, status, data, compressed=False):
        body = data if compressed else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if compressed:
            self.send_header("Content-Encoding", "gzip")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if urlsplit(self.path).path == "/street/demand/options.json":
            return self.reply(200, options(self.server.custom))
        super().do_GET()

    def do_POST(self):
        if self.path != "/street/demand/replay" or not self.server.custom:
            return self.reply(404, {"error": "unavailable"})
        if not local_request(self.headers.get("Host"), self.headers.get("Origin")):
            return self.reply(403, {"error": "local_only"})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 1024 or self.headers.get_content_type() != "application/json":
                raise ValueError("Expected a short JSON request")
            policy, people = parse_request(self.rfile.read(size))
        except ValueError:
            return self.reply(400, {"error": "invalid"})
        if not RUNNING.acquire(blocking=False):
            return self.reply(409, {"error": "busy"})
        try:
            payload = replay_bytes(policy, people)
        except Exception as exc:
            self.log_error("SUMO replay failed: %s", exc)
            return self.reply(500, {"error": "simulation"})
        finally:
            RUNNING.release()
        self.reply(200, payload, compressed=True)


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", PORT), Viewer) as server:
        server.custom = bool(shutil.which("sumo") and find_spec("traci") and find_spec("sumolib"))
        mode = "SUMO 직접 입력" if server.custom else "저장된 인원 선택"
        print(f"http://127.0.0.1:{PORT}/street/ · {mode}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
