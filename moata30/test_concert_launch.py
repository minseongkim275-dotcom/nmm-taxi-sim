"""One-command export and the local demo server. No SUMO process and no browser."""

from contextlib import redirect_stderr, redirect_stdout
import http.client
import io
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest import mock

from . import concert, concert_replay, concert_serve as serve, live

RUN = "concert5_run_strict-0a1b2c3d"


class ExportTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def run_main(self, argv, status="normal", completed=True, publish=None):
        """main() with preparation, SUMO and the conversion replaced."""

        def clone(group, name, inputs):
            folder = group / name
            folder.mkdir()
            live.write(folder / "summary.json", dict(status=status if name == "strict" else "normal"))
            return folder

        out = io.StringIO()
        with mock.patch.object(concert, "ROOT", self.root), mock.patch.object(
            concert, "prepare", return_value={}
        ), mock.patch.object(concert, "clone", clone), mock.patch.object(
            concert, "drive"
        ), mock.patch.object(
            concert, "summarize", return_value=completed
        ), mock.patch.object(
            concert_replay, "publish", side_effect=publish
        ) as published, redirect_stdout(out):
            code = concert.main(argv)
        return code, [call.args for call in published.call_args_list], out.getvalue()

    def test_export_publishes_only_the_new_strict_run(self):
        code, calls, _ = self.run_main(["--pair", "--export"])
        (group,) = self.root.iterdir()
        self.assertEqual((code, calls), (0, [(group / "strict",)]))

    def test_nothing_is_published_without_the_option(self):
        for argv in ([], ["--pair"]):
            self.assertEqual(self.run_main(argv)[:2], (0, []))

    def test_failed_or_partial_strict_run_is_not_published(self):
        for status in ("failed", "partial"):
            with self.subTest(status):
                self.assertEqual(self.run_main(["--export"], status)[:2], (1, []))

    def test_failed_control_does_not_hide_a_complete_strict_run(self):
        code, calls, _ = self.run_main(["--pair", "--export"], completed=False)
        self.assertEqual((code, len(calls)), (1, 1))

    def test_failed_conversion_is_reported_with_the_command_to_repeat(self):
        for error in (ValueError("x"), KeyError("x")):
            code, _, out = self.run_main(["--export"], publish=error)
            self.assertEqual(code, 1)
            self.assertIn("moata30.concert_replay", out)

    def test_shortened_run_and_summary_reject_export(self):
        for argv in (["--until", "600", "--export"], ["--summarize", "x", "--export"]):
            with self.subTest(argv), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as stopped:
                    concert.options(argv)
                self.assertEqual(stopped.exception.code, 2)

    def test_equal_runs_are_described_in_words(self):
        for name in concert.TELEPORT_S:
            (self.root / name).mkdir()
            live.write(self.root / name / "run.json", {})
        for value, text in ((None, "첫 사건 차이 없음"), (425, "첫 사건 차이 425초")):
            pair = dict(inputs_match=True, comparable=True, first_event_difference_s=value)
            out = io.StringIO()
            with mock.patch.object(
                concert.report, "write_run", return_value=dict(status="normal")
            ), mock.patch.object(concert.report, "lines", return_value=[]), mock.patch.object(
                concert.report, "write_pair", return_value=pair
            ), redirect_stdout(out):
                self.assertTrue(concert.summarize(self.root))
            self.assertIn(text, out.getvalue())
            self.assertNotIn("None", out.getvalue())


class ServeTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "모아타 시연"
        self.data = self.root / serve.DATA
        for name in ("concert.html", "concert.mjs", "view.mjs", "concert.py", "index.html"):
            self.put(f"moata30/{name}", name)
        self.put("moata30/data/live/manifest.json", "{}")
        self.put("moata30/runs/concert5/x/run.json", "{}")
        for name in ("roads", "chunk-0000"):
            self.put(f"{serve.DATA}/{RUN}/{name}.json.gz", "gz")
        self.manifest = dict(
            concert=dict(radius_m=5000),
            files=dict(roads=f"{RUN}/roads.json.gz"),
            chunks=[dict(file=f"{RUN}/chunk-0000.json.gz")],
        )
        self.save()

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def save(self):
        self.put(f"{serve.DATA}/manifest.json", json.dumps(self.manifest))

    def start(self, port=0):
        server = serve.listen(self.root, port)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        return server

    def get(self, server, path, method="GET", **headers):
        link = http.client.HTTPConnection(serve.HOST, server.server_port, timeout=5)
        try:
            link.request(method, path, headers=headers)
            response = link.getresponse()
            return response.status, response.getheader("Content-Type"), response.read()
        finally:
            link.close()

    def test_demo_files_are_served_from_a_root_with_spaces_and_hangul(self):
        server = self.start()
        self.assertEqual(server.server_address[0], "127.0.0.1")
        self.assertEqual(
            self.get(server, serve.PAGE + "?t=1"), (200, "text/html; charset=utf-8", b"concert.html")
        )
        self.assertIn("javascript", self.get(server, "/moata30/concert.mjs")[1])
        self.assertEqual(self.get(server, f"/{serve.DATA}/manifest.json")[0], 200)
        # Without Content-Encoding, because the page unpacks the file itself.
        self.assertEqual(
            self.get(server, f"/{serve.DATA}/{RUN}/roads.json.gz"), (200, "application/gzip", b"gz")
        )
        self.assertEqual(self.get(server, serve.PAGE, "HEAD")[2], b"")

    def test_everything_else_is_hidden(self):
        self.put(f"{serve.DATA}/.staging-1/roads.json.gz", "x")
        self.put(f"{serve.DATA}/{RUN}/notes.txt", "x")
        (self.data / RUN / "lanes.json.gz").symlink_to(self.root / "moata30/concert.py")
        server = self.start()
        for path in (
            "/",
            "/moata30/",
            "/moata30/index.html",
            "/moata30/concert.py",
            "/moata30/data/live/manifest.json",
            "/moata30/runs/concert5/x/run.json",
            f"/{serve.DATA}/",
            f"/{serve.DATA}/{RUN}/",
            f"/{serve.DATA}/{RUN}/notes.txt",
            f"/{serve.DATA}/{RUN}/lanes.json.gz",
            f"/{serve.DATA}/.staging-1/roads.json.gz",
            f"/{serve.DATA}/../live/manifest.json",
            f"/{serve.DATA}/%2e%2e/live/manifest.json",
        ):
            with self.subTest(path):
                self.assertEqual(self.get(server, path)[0], 404)
        self.assertEqual(self.get(server, serve.PAGE, Host="example.com")[0], 404)

    def test_a_used_port_is_left_to_its_owner(self):
        for host in ("127.0.0.1", ""):
            with self.subTest(host), socket.socket() as other:
                other.bind((host, 0))
                other.listen()
                port = other.getsockname()[1]
                with serve.listen(self.root, port) as server:
                    self.assertNotEqual(server.server_port, port)

    def test_missing_or_damaged_recording_explains_what_to_run(self):
        def broken():
            out = io.StringIO()
            with mock.patch.object(serve, "listen") as listen, redirect_stdout(out):
                self.assertEqual(serve.main(["--no-open"], self.root), 1)
            listen.assert_not_called()
            self.assertIn("moata30.concert --export", out.getvalue())

        serve.check(self.root)
        self.manifest["concert"]["radius_m"] = 30000
        self.save()
        broken()
        self.manifest["concert"]["radius_m"] = 5000
        self.save()
        (self.data / RUN / "chunk-0000.json.gz").unlink()
        broken()
        self.put(f"{serve.DATA}/manifest.json", "{")
        broken()
        (self.data / "manifest.json").unlink()
        broken()

    def test_browser_opens_only_when_wanted_and_control_c_ends_cleanly(self):
        for argv, opened in (([], 1), (["--no-open"], 0)):
            out = io.StringIO()
            with mock.patch.object(serve.webbrowser, "open", return_value=True) as browser, (
                mock.patch.object(serve.Server, "serve_forever", side_effect=KeyboardInterrupt)
            ), redirect_stdout(out):
                self.assertEqual(serve.main(argv, self.root), 0)
            self.assertEqual(browser.call_count, opened)
            self.assertIn(serve.PAGE, out.getvalue())
            self.assertIn("Control+C", out.getvalue())

    def test_launcher_prefers_the_project_python(self):
        text = (Path(serve.__file__).parent / "공연5km.command").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("#!/bin/bash\n"))
        self.assertLess(text.index("moata30/.venv/bin/python"), text.index("exec python3"))
        self.assertIn('cd "$(dirname "$0")/.."', text)


if __name__ == "__main__":
    unittest.main()
