import json
import unittest
from collections import Counter
from io import BytesIO
from pathlib import Path

from jamsil.access.extract import CENTER, RADIUS_M, distance, osm_features, taxi_features


class ExtractTest(unittest.TestCase):
    def test_only_active_city_stands_and_current_coordinates(self):
        row = {
            "layerGubn": "TAXI",
            "taxiStatnId": "S-17",
            "useYn": "Y",
            "itlpc": "잠실 학생체육관 입구",
            "xcrd": 127.07656,
            "ycrd": 37.51179,
            "orgXcrd": "127.090108",
            "orgYcrd": "37.50755",
            "atdrcNm": "송파구",
            "adres": "올림픽로 25",
            "taxiStatnTy": "쉘터형",
        }
        rows = [row, dict(row, useYn="N"), dict(row, xcrd=126), dict(row, layerGubn="BUS")]
        (stand,) = list(taxi_features(rows))
        self.assertEqual(stand["id"], "seoul:S-17")
        self.assertEqual(stand["geometry"]["coordinates"], [127.07656, 37.51179])
        self.assertEqual(stand["properties"]["name"], row["itlpc"])
        self.assertEqual(stand["properties"]["source"], "seoul")
        self.assertTrue(520 < stand["properties"]["distance_m"] < 535)

    def test_relevant_gates_only_and_no_taxis_from_unverified_nodes(self):
        xml = """<osm>
            <node id="3975338449" lon="127.0734626" lat="37.5118784">
                <tag k="barrier" v="gate"/><tag k="name" v="남문"/>
            </node>
            <node id="1" lon="127.078" lat="37.513"><tag k="barrier" v="gate"/></node>
            <node id="2" lon="127.078" lat="37.513"><tag k="amenity" v="taxi"/></node>
            <node id="3" lon="127.074" lat="37.511">
                <tag k="railway" v="subway_entrance"/><tag k="ref" v="3"/>
                <tag k="description" v="종합운동장역 3번출구"/>
            </node>
            <node id="4" lon="127.074" lat="37.511">
                <tag k="railway" v="subway_entrance"/><tag k="name" v="다른 역"/>
            </node>
        </osm>"""
        gate, entrance = list(osm_features(BytesIO(xml.encode())))
        self.assertEqual(gate["id"], "osm:node/3975338449")
        self.assertEqual(gate["properties"]["venue"], "complex")
        self.assertEqual(entrance["properties"]["name"], "종합운동장역 3번출구")
        self.assertEqual(entrance["properties"]["ref"], "3")

    def test_distinguishes_crossing_geometries_and_does_not_bridge_outside_ways(self):
        xml = b"""<osm>
            <node id="1" lon="127.071" lat="37.510"/>
            <node id="2" lon="127.072" lat="37.510"><tag k="highway" v="crossing"/></node>
            <node id="3" lon="127.120" lat="37.510"/>
            <node id="4" lon="127.074" lat="37.510"/>
            <node id="5" lon="127.075" lat="37.510"/>
            <way id="6"><nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="4"/><nd ref="5"/>
                <tag k="highway" v="footway"/><tag k="footway" v="sidewalk"/>
            </way>
            <way id="7"><nd ref="1"/><nd ref="2"/><tag k="highway" v="cycleway"/>
                <tag k="cycleway" v="crossing"/><tag k="foot" v="designated"/>
            </way>
            <way id="8"><nd ref="1"/><nd ref="2"/><tag k="highway" v="cycleway"/></way>
            <way id="9"><nd ref="1"/><nd ref="2"/><tag k="highway" v="footway"/>
                <tag k="access" v="private"/>
            </way>
        </osm>"""
        features = list(osm_features(BytesIO(xml)))
        self.assertEqual(len({f["id"] for f in features}), 4)
        self.assertEqual(
            [(f["properties"]["kind"], f["geometry"]["type"]) for f in features],
            [
                ("crossing", "Point"),
                ("sidewalk", "LineString"),
                ("sidewalk", "LineString"),
                ("crossing", "LineString"),
            ],
        )
        self.assertEqual(
            features[2]["geometry"]["coordinates"], [[127.074, 37.51], [127.075, 37.51]]
        )


class AccessSnapshotTest(unittest.TestCase):
    def test_coverage_and_provenance(self):
        data = json.loads(Path(__file__).with_name("access.geojson").read_bytes())
        meta, features = data["metadata"], data["features"]
        self.assertEqual(meta["center"], list(CENTER))
        self.assertEqual(meta["radius_m"], RADIUS_M)
        self.assertEqual(meta["counts"], Counter(f["properties"]["kind"] for f in features))
        self.assertEqual(len(features), len({f["id"] for f in features}))
        self.assertEqual(
            set(meta["counts"]), {"gate", "entrance", "taxi", "crossing", "sidewalk", "footway"}
        )
        for source in meta["sources"].values():
            self.assertRegex(source["sha256"], "^[a-f0-9]{64}$")
        taxis, gates = {}, set()
        for f in features:
            props, geometry = f["properties"], f["geometry"]
            self.assertIn(props["source"], meta["sources"])
            points = geometry["coordinates"]
            if geometry["type"] == "Point":
                points = [points]
            else:
                self.assertEqual(geometry["type"], "LineString")
                self.assertGreaterEqual(len(points), 2)
            self.assertTrue(all(distance(p) <= RADIUS_M for p in points), f["id"])
            if props["kind"] == "taxi":
                self.assertEqual(props["source"], "seoul")
                taxis[props["source_id"]] = geometry["coordinates"]
            elif props["kind"] == "gate":
                gates.add(props["venue"])
        self.assertEqual(gates, {"complex", "stadium", "baseball"})
        self.assertEqual(taxis["S-17"], [127.07656, 37.51179])
        self.assertEqual(taxis["S-50"], [127.07472, 37.51092])
        self.assertNotIn("S-16", taxis)
