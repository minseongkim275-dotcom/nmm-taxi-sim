import gzip
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from micro import presets
from micro.batch import SCENARIOS


class PresetTest(unittest.TestCase):
    def test_compact_json_has_reproducible_gzip_header_and_payload(self):
        data = {"policy": "liveStress", "people": 750, "persons": []}
        blob = presets.encode(data)
        self.assertEqual(blob, presets.encode(data))
        self.assertEqual(blob[:8], b"\x1f\x8b\x08\x00\x00\x00\x00\x00")
        self.assertEqual(gzip.decompress(blob), b'{"policy":"liveStress","people":750,"persons":[]}')
        with self.assertRaises(ValueError):
            presets.encode({"speed": float("nan")})

    def test_every_alternative_uses_the_external_policy_and_exact_demand(self):
        def clip(policy, people):
            return {"policy": policy, "people": people, "vehicles": [{"id": "cab"}]}

        with TemporaryDirectory() as directory, patch.object(
            presets.replay, "build_replay", side_effect=clip
        ):
            output = Path(directory) / "demand"
            size = presets.build(output)
            expected = {
                f"{key}-{n}.json.gz": clip(key, n) for key in SCENARIOS for n in (250, 750)
            }
            self.assertEqual({path.name for path in output.iterdir()}, set(expected))
            self.assertEqual(size, sum(path.stat().st_size for path in output.iterdir()))
            for name, data in expected.items():
                self.assertEqual(json.loads(gzip.decompress((output / name).read_bytes())), data)
