"""이미 변환된 잠실 공연 종료 5km 기록을 이 컴퓨터에서만 재생한다. SUMO는 필요 없다.

    moata30/.venv/bin/python -B -m moata30.concert_serve             # 브라우저를 연다
    moata30/.venv/bin/python -B -m moata30.concert_serve --no-open   # 주소만 출력한다

Only the demo page, its modules and data/concert5 are served, on the loopback address.
Everything else, including directory listings and the 30 km recording, answers 404.
Standard library only, so the page also opens without the project environment.
"""

import argparse
import errno
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import socketserver
import sys
import webbrowser

ROOT = Path(__file__).resolve().parent.parent
HOST = "127.0.0.1"
PORT = 8055
PAGE = "/moata30/concert.html"
DATA = "moata30/data/concert5"
STATIC = re.compile(r"/moata30/(concert\.html|concert\.css|concert[a-z_]*\.mjs|view\.mjs|live\.mjs)")
# A recording folder never starts with a dot, unlike an unfinished conversion.
RECORD = re.compile(
    rf"/{DATA}/(manifest\.json|[A-Za-z0-9_-][A-Za-z0-9_.-]*/"
    r"(roads|lanes|events|metrics|chunk-\d+)\.json\.gz)"
)
TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".gz": "application/gzip",  # the page unpacks these itself
}
HELP = """먼저 저장소 루트에서 주행과 재생 변환을 한 번 실행하세요.
    moata30/.venv/bin/python -B -m moata30.concert --export
완료한 뒤 공연5km.command를 다시 열면 됩니다."""


def allowed(root, path):
    """The file behind an exact public path, or None. Links must not lead elsewhere."""
    if STATIC.fullmatch(path):
        base = root / "moata30"
    elif RECORD.fullmatch(path):
        base = root / DATA
    else:
        return None
    file = (root / path[1:]).resolve()
    return file if base.resolve() in file.parents and file.is_file() else None


def check(root):
    """Raise ValueError unless a complete 5 km recording can be shown."""
    path = root / DATA / "manifest.json"
    if not path.is_file():
        raise ValueError("재생할 5km 공연 기록이 없습니다.")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        radius = manifest["concert"]["radius_m"]
        files = [*manifest["files"].values(), *(c["file"] for c in manifest["chunks"])]
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise ValueError("5km 공연 기록 목록(manifest.json)을 읽을 수 없습니다.") from error
    if radius != 5000 or not manifest["chunks"]:
        raise ValueError("5km 공연 종료 기록이 아닙니다.")
    missing = [name for name in files if allowed(root, f"/{DATA}/{name}") is None]
    if missing:
        raise ValueError(f"5km 공연 기록의 파일 {len(missing)}개가 없습니다. 예: {missing[0]}")
    if allowed(root, PAGE) is None:
        raise ValueError(f"재생 화면 파일이 없습니다. {PAGE[1:]}")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        host, port = self.server.server_address[:2]
        file = None
        # Another web site must not read the page through a renamed host.
        if self.headers.get("Host") in (f"{host}:{port}", f"localhost:{port}"):
            file = allowed(self.server.root, self.path.split("?", 1)[0])
        try:
            if file is None:
                self.send_error(404)
                return
            body = file.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", TYPES[file.suffix])
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except ConnectionError:
            self.close_connection = True  # the page drops requests while seeking

    do_HEAD = do_GET

    def log_message(self, *args):
        pass


class Server(ThreadingHTTPServer):
    # With address reuse macOS could take a port over from a server on all addresses.
    allow_reuse_address = False
    daemon_threads = True

    def __init__(self, root, port):
        self.root = root
        super().__init__((HOST, port), Handler)

    def server_bind(self):
        # HTTPServer also looks up the host name, which can stall on macOS.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def listen(root, port=PORT):
    """The usual port, or a free one if another program already has it."""
    try:
        return Server(root, port)
    except OSError as error:
        if error.errno != errno.EADDRINUSE:
            raise
        return Server(root, 0)


def main(argv=None, root=ROOT):
    p = argparse.ArgumentParser(description="이미 만든 5km 공연 종료 기록을 재생합니다.")
    p.add_argument("--no-open", action="store_true", help="브라우저를 자동으로 열지 않음")
    args = p.parse_args(argv)
    try:
        check(root)
    except ValueError as error:
        print(f"{error}\n\n{HELP}", flush=True)
        return 1
    with listen(root) as server:
        url = f"http://{HOST}:{server.server_port}{PAGE}"
        if server.server_port != PORT:
            print(f"{PORT} 포트가 사용 중이라 빈 포트로 열었습니다.")
        print(f"잠실 공연 종료 5km 재생\n    {url}\n종료: 이 창에서 Control+C", flush=True)
        try:
            if not args.no_open and not webbrowser.open(url):
                print("브라우저를 열지 못했습니다. 위 주소를 직접 열어 주세요.", flush=True)
            server.serve_forever()
        except KeyboardInterrupt:
            print("\n재생 서버를 종료했습니다.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except OSError as error:
        sys.exit(f"재생 서버를 열지 못했습니다: {error}")
