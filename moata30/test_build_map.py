import unittest
import tempfile
from pathlib import Path
import xml.etree.ElementTree as ET
from pyproj import Geod
from .build_map import extract, inside, fingerprint


CENTER = (127.072750, 37.515889)


class ExtractTest(unittest.TestCase):
    def test_radius_is_ellipsoidal_and_not_bbox(self):
        geod = Geod(ellps="WGS84")
        for angle in (0, 90, 220):
            for d, expected in [(29999.95, True), (30000.05, False)]:
                x, y, _ = geod.fwd(*CENTER, angle, d)
                self.assertEqual(inside(*CENTER, 30000, x, y), expected)

    def test_keep_way_refs_signal_and_matching_turn_only(self):
        with tempfile.TemporaryDirectory() as folder:
            src, dst = Path(folder) / "raw.osm", Path(folder) / "roads.osm"
            src.write_text("""<osm version="0.6">
            <node id="10" lon="127.07275" lat="37.515889"><tag k="highway" v="traffic_signals"/></node>
            <node id="11" lon="127.074" lat="37.515"/>
            <node id="12" lon="128" lat="38"/>
            <node id="13" lon="128" lat="38.1"/>
            <way id="15"><nd ref="11"/><nd ref="10"/><tag k="highway" v="residential"/></way>
            <way id="16"><nd ref="10"/><nd ref="12"/><tag k="highway" v="primary"/></way>
            <way id="17"><nd ref="12"/><nd ref="13"/><tag k="highway" v="primary"/></way>
            <relation id="30"><member type="way" role="from" ref="15"/>
            <member type="way" role="to" ref="16"/><member type="node" role="via" ref="10"/>
            <tag k="type" v="restriction"/><tag k="restriction" v="no_left_turn"/></relation>
            <relation id="31"><member type="way" ref="17" role="from"/><tag k="type" v="restriction"/></relation>
            </osm>""")
            stats = extract(src, dst, CENTER, 30000)
            data = ET.parse(dst)
            self.assertEqual([w.get("id") for w in data.findall("way")], ["15", "16"])
            self.assertEqual([w.get("id") for w in data.findall("node")], ["10", "11", "12"])
            self.assertIsNotNone(data.find("node/tag[@v='traffic_signals']"))
            self.assertEqual(stats["restrictions"], 1)
            self.assertEqual(data.find("relation").get("id"), "30")
            self.assertNotEqual(fingerprint(src), fingerprint(dst))

    def test_car_network_preserves_turns_and_does_not_guess_unrestricted_uturns(self):
        from .build_map import conversion_flags

        flags = conversion_flags()
        self.assertEqual(flags[flags.index("--keep-edges.by-vclass") + 1], "passenger")
        self.assertIn("--osm.turn-lanes", flags)
        self.assertIn("--osm.lane-access", flags)
        self.assertNotIn("--no-internal-links", flags)
        self.assertNotIn("--ignore-errors", flags)
        self.assertIn("--no-turnarounds.except-turnlane", flags)

    def test_cache_depends_on_map_inputs_not_seed(self):
        from .build_map import map_key

        s = dict(center=dict(lon=CENTER[0], lat=CENTER[1]), radius_m=30000, seed=11)
        key = map_key(s, "1.27")
        self.assertEqual(map_key(dict(s, seed=22), "1.27"), key)
        self.assertNotEqual(map_key(dict(s, radius_m=2000), "1.27"), key)
        self.assertNotEqual(map_key(s, "1.28"), key)

    def test_missing_speed_and_lanes_only_fill_from_defaults_and_matching_carriageway(self):
        from .build_map import prepare_ways

        with tempfile.TemporaryDirectory() as folder:
            src, dst = Path(folder) / "roads.osm", Path(folder) / "prepared.osm"
            explicit = '<tag k="maxspeed" v="40"/><tag k="lanes" v="4"/>'

            def road(n, attrs):
                return f'<way id="{n}"><nd ref="1"/><nd ref="2"/><tag k="highway" v="primary"/><tag k="name" v="올림픽로"/>{attrs}</way>'

            one = '<tag k="oneway" v="yes"/>'
            src.write_text(
                '<osm version="0.6">'
                + road(1, one + explicit)
                + road(2, one + explicit)
                + road(3, one)
                + road(4, "")
                + road(5, one + '<tag k="maxspeed:forward" v="60"/>')
                + "</osm>"
            )
            prep = prepare_ways(src, dst, {"primary": 50})
            ways = [
                {t.get("k"): t.get("v") for t in w.findall("tag")}
                for w in ET.parse(dst).findall("way")
            ]
            self.assertEqual(ways[0]["maxspeed"], "40")
            self.assertEqual(ways[2]["maxspeed"], "50")
            self.assertEqual(ways[2]["lanes"], "4")
            self.assertNotIn("lanes", ways[3])
            self.assertNotIn("maxspeed", ways[4])
            self.assertEqual(prep["speed_fallbacks"], 2)

    def test_packaged_source_has_to_match_circle_format_and_digest(self):
        from .build_map import bundled_extract, map_key
        import json

        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            key = map_key(dict(center=dict(lon=CENTER[0], lat=CENTER[1]), radius_m=30000), "1.27")
            path = data / "radius30km.osm.pbf"
            path.write_bytes(b"test")
            (data / "snapshot.json").write_text(
                json.dumps(dict(key=key, osm_sha256=fingerprint(path)))
            )
            self.assertEqual(bundled_extract(key, data)[0], path)
            self.assertIsNone(bundled_extract(dict(key, radius_m=10000), data))
            self.assertIsNone(bundled_extract(dict(key, extract_format=3), data))
            path.write_bytes(b"corrupt")
            with self.assertRaises(ValueError):
                bundled_extract(key, data)
