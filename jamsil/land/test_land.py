import gzip
import json
import unittest
from types import SimpleNamespace

from jamsil.land import DATA, polygons
from jamsil.land.extract import BBOX, classify, rings


class LandTest(unittest.TestCase):
    def test_join_reversed_fragments_and_separate_outer_rings(self):
        pieces = [[1, 2, 3], [1, 4], [4, 3], [8, 9, 10, 8]]
        self.assertEqual(rings(pieces), [[1, 2, 3, 4, 1], [8, 9, 10, 8]])

    def test_missing_bank_is_not_joined_across_the_river(self):
        with self.assertRaises(ValueError):
            rings([[1, 2, 3], [3, 4]])

    def test_does_not_buffer_linear_waterways_or_label_entire_complex_as_pitch(self):
        self.assertIsNone(classify({"waterway": "river", "name": "한강"}))
        self.assertIsNone(classify({"leisure": "sports_centre", "sport": "multi"}))
        self.assertEqual(classify({"building": "yes", "leisure": "stadium"}), "stadium")
        self.assertEqual(classify({"building": "yes", "leisure": "sports_centre"}), "building")
        self.assertEqual(classify({"leisure": "pitch", "sport": "baseball"}), "pitch")

    def test_bundled_polygons_have_provenance_and_stay_inside_osm_bounds(self):
        data = json.loads(gzip.decompress(DATA.read_bytes()))
        self.assertEqual(data["metadata"]["incomplete_relations"], [])
        for source in data["metadata"]["sources"]:
            self.assertRegex(source["sha256"], "^[a-f0-9]{64}$")
        xmin, ymin, xmax, ymax = BBOX
        features = data["features"]
        self.assertEqual(len(set(f["id"] for f in features)), len(features))
        names = {}
        for feature in features:
            geom, props = feature["geometry"], feature["properties"]
            self.assertEqual(geom["type"], "Polygon")
            names.setdefault(props["kind"], set()).add(props.get("name"))
            for ring in geom["coordinates"]:
                self.assertGreaterEqual(len(ring), 4)
                self.assertEqual(ring[0], ring[-1])
                self.assertTrue(all(xmin <= x <= xmax and ymin <= y <= ymax for x, y in ring))
        self.assertLessEqual({"석촌호수", "탄천", "한강"}, names["water"])
        self.assertLessEqual({"올림픽 주경기장", "잠실야구장"}, names["stadium"])

    def test_projection_preserves_inner_rings(self):
        net = SimpleNamespace(convertLonLat2XY=lambda x, y: (x * 88000, y * 111000))
        result = polygons(net)
        self.assertEqual(
            {p["kind"] for p in result}, {"park", "water", "building", "stadium", "pitch"}
        )
        for kind in ("stadium", "water"):
            self.assertTrue(any(p["kind"] == kind and p.get("holes") for p in result))
        for item in result:
            for ring in [item["points"], *item.get("holes", [])]:
                self.assertEqual(ring[0], ring[-1])
                self.assertTrue(all(v == round(v, 1) for xy in ring for v in xy))
