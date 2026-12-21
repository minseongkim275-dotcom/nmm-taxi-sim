import gzip
import json
import unittest
from http.client import HTTPMessage
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

from micro import web


class PassengerWebTests(unittest.TestCase):
    def setUp(self):
        web.replay_bytes.cache_clear()
        self.addCleanup(web.replay_bytes.cache_clear)

    def test_replay_request_rejects_untrusted_or_malformed_input(self):
        host = "127.0.0.1:8000"
        origin = "http://" + host
        self.assertTrue(web.local_request(host, origin))
        self.assertFalse(web.local_request(host, "https://example.org"))
        self.assertFalse(web.local_request("example.org:8000", "http://example.org:8000"))
        for body in [b"[]", b"null", b"bad", b'{"people":300}',
                     b'{"policy":"A","people":true}', b'{"policy":"../C","people":5}',
                     b'{"policy":"live","people":1001}', b'{"policy":"B","people":0}']:
            with self.subTest(body=body), self.assertRaises(ValueError):
                web.parse_request(body)
        self.assertEqual(web.parse_request(b'{"policy":"liveStress","people":321}'),
                         ("liveStress", 321))

    def test_custom_replays_are_cached_by_both_policy_and_passengers(self):
        def generate(policy, people):
            return {"policy": policy, "people": people}

        with patch.object(web, "build_replay", side_effect=generate) as build:
            for policy, count in [("live", 300), ("live", 300), ("live", 301), ("A", 301)]:
                payload = web.replay_bytes(policy, count)
                self.assertEqual(json.loads(gzip.decompress(payload)), {"policy": policy, "people": count})
            self.assertEqual(build.call_count, 3)

    def test_options_match_runtime_support(self):
        self.assertEqual(web.options(False)["presets"], [250, 500, 750])
        self.assertNotIn("max", web.options(False))
        self.assertEqual(web.options(True)["max"], 1000)

    def test_local_post_returns_compressed_clip_and_releases_slot_after_error(self):
        body = b'{"policy":"liveStress","people":321}'

        def post():
            handler = object.__new__(web.Viewer)
            handler.path = "/street/demand/replay"
            handler.server = SimpleNamespace(custom=True)
            handler.request_version = "HTTP/1.1"
            handler.headers = HTTPMessage()
            handler.headers["Host"] = "127.0.0.1:8000"
            handler.headers["Origin"] = "http://127.0.0.1:8000"
            handler.headers["Content-Type"] = "application/json"
            handler.headers["Content-Length"] = str(len(body))
            handler.rfile = BytesIO(body)
            handler.wfile = BytesIO()
            handler.log_request = handler.log_error = lambda *args: None
            handler.do_POST()
            return handler.wfile.getvalue().split(b"\r\n\r\n", 1)

        with web.RUNNING:
            self.assertIn(b"409", post()[0])
        with patch.object(web, "build_replay", side_effect=RuntimeError("unavailable")):
            self.assertIn(b"500", post()[0])
        with patch.object(web, "build_replay", return_value=json.loads(body)):
            headers, payload = post()
            self.assertIn(b"200 OK", headers)
            self.assertIn(b"Content-Encoding: gzip", headers)
            self.assertEqual(json.loads(body), json.loads(gzip.decompress(payload)))
