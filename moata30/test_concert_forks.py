"""The 5 km fork limits: right lanes, nothing else changed, source kept, cache checked."""

import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock
from xml.etree import ElementTree as ET

import pyproj

from . import build_map, concert_forks, live
from .test_fork_safety import NAMBU, YEONGDONG, fork

NAME = "jamsil-live.net.xml.gz"


def network(rows, sides=None, paths=None):
    """The test fork as netconvert writes it: paths and limits sit on internal lanes."""
    root = fork(rows)
    inner = {}
    for c in root.findall("connection"):
        via = c.get("via")
        name, index = via.rsplit("_", 1)
        if name not in inner:
            inner[name] = ET.Element("edge", id=name, function="internal")
        path = (paths or {}).get(via, c.attrib.pop("path"))
        c.attrib.pop("path", None)
        ET.SubElement(
            inner[name], "lane", dict(id=via, index=index, speed="10", length="60", shape=path),
            **(sides or {}).get(via, {}),
        )  # fmt: skip
    root[1:1] = inner.values()
    ET.indent(root)
    return ET.tostring(root)


class DistrictTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.map = Path(folder.name)
        patcher = mock.patch.object(build_map, "MAP", self.map)
        patcher.start()
        self.addCleanup(patcher.stop)

    def district(self, rows, **options):
        text = network(rows, **options)
        location = ET.fromstring(text).find("location")
        x, y = map(float, rows[0][4].split()[0].split(","))
        proj = pyproj.Proj(location.get("projParameter"))
        lon, lat = proj(x + 500000, y, inverse=True)
        self.settings = dict(center=dict(lon=lon, lat=lat), radius_m=5000)
        self.source = self.map / "concert5" / "base" / NAME
        self.source.parent.mkdir(parents=True, exist_ok=True)
        self.source.write_bytes(gzip.compress(text, mtime=0))
        self.base = dict(
            key=dict(radius_m=5000, center=self.settings["center"]),
            net_sha256=build_map.fingerprint(self.source),
            provider="p",
            license="l",
            osm_sha256="o",
            warnings=[],
        )
        return self.run_district()

    def run_district(self):
        with mock.patch.object(
            concert_forks.concert_map, "district", return_value=(self.source, self.base)
        ):
            return concert_forks.district(self.settings)

    def lanes(self, path):
        with gzip.open(path) as f:
            return {v.get("id"): dict(v.attrib) for v in ET.parse(f).getroot().iter("lane")}

    def test_only_the_unsafe_change_is_closed(self):
        # The same layout as 969906842: lane 1 -> 1 beside a path shared by lane 0.
        net, meta = self.district(NAMBU)
        before, after = self.lanes(self.source), self.lanes(net)
        self.assertEqual(after.pop(":x_1_1"), dict(before.pop(":x_1_1"), changeRight="authority"))
        self.assertEqual(after, before)
        row = meta["district_forks"]
        self.assertEqual(
            row["changes"],
            [dict(junction="x", connection=["i", "main", "1", "1"], lane=":x_1_1",
                  side="changeRight", before=None, after="authority")],
        )  # fmt: skip
        self.assertTrue(row["assumption"])
        self.assertTrue(all(r["applied"] for r in row["confirmed"]))

    def test_source_and_standard_keys_are_kept(self):
        net, meta = self.district(NAMBU)
        self.assertEqual(build_map.fingerprint(self.source), self.base["net_sha256"])
        self.assertEqual(net.parent.parent, self.map / "concert5-forks")
        self.assertEqual(net.name, NAME)
        self.assertEqual(meta["net_sha256"], build_map.fingerprint(net))
        self.assertNotEqual(meta["net_sha256"], self.base["net_sha256"])
        self.assertEqual(meta["district_forks"]["source_net_sha256"], self.base["net_sha256"])
        self.assertEqual(meta["key"]["radius_m"], 5000)
        for name in ("provider", "license", "osm_sha256"):
            self.assertEqual(meta[name], self.base[name])
        self.assertNotIn("district_forks", self.base["key"])

    def test_existing_limits_stay_as_they_are(self):
        old = {":x_1_2": dict(changeRight="authority"), ":x_1_1": dict(changeRight="bus")}
        net, meta = self.district(YEONGDONG, sides=old)
        lanes = self.lanes(net)
        self.assertEqual(lanes[":x_1_2"], self.lanes(self.source)[":x_1_2"])
        self.assertEqual(lanes[":x_1_1"]["changeRight"], "bus")
        self.assertEqual(lanes[":x_1_1"]["changeLeft"], "authority")
        row = meta["district_forks"]
        self.assertEqual((row["already_closed"], row["changed"]), (1, 1))

    def test_a_value_that_still_admits_cars_is_replaced_and_recorded(self):
        net, meta = self.district(NAMBU, sides={":x_1_1": dict(changeRight="bus passenger")})
        self.assertEqual(self.lanes(net)[":x_1_1"]["changeRight"], "authority")
        self.assertEqual(meta["district_forks"]["changes"][0]["before"], "bus passenger")

    def test_path_that_does_not_reach_the_exit_lane_is_held(self):
        path = "32037.06,28787.41 32007,28799"
        net, meta = self.district(NAMBU, paths={":x_1_1": path})
        self.assertEqual(self.lanes(net), self.lanes(self.source))
        row = meta["district_forks"]
        self.assertEqual((row["changes"], row["held"][0]["junction"]), ([], "x"))
        self.assertTrue(row["held"][0]["reason"])
        self.assertEqual(meta["warnings"][0]["count"], 1)

    def test_cache_is_reused_and_a_changed_file_is_refused(self):
        net, meta = self.district(NAMBU)
        with mock.patch.object(concert_forks, "_build", side_effect=AssertionError):
            self.assertEqual(self.run_district(), (net, meta))
        self.assertEqual(live.read(net.parent / "manifest.json"), meta)
        net.write_bytes(self.source.read_bytes())
        with self.assertRaises(ValueError):
            self.run_district()

    def test_any_other_difference_is_an_error_and_leaves_no_cache(self):
        real = concert_forks.patch

        def tamper(source, output, changes):
            real(source, output, changes)
            text = gzip.decompress(output.read_bytes())
            output.write_bytes(gzip.compress(text.replace(b'speed="10"', b'speed="11"', 1)))

        with mock.patch.object(concert_forks, "patch", tamper):
            with self.assertRaises(ValueError):
                self.district(NAMBU)
        self.assertEqual(list((self.map / "concert5-forks").iterdir()), [])

    def test_missing_lane_or_limit_is_an_error(self):
        self.district(NAMBU)
        change = dict(lane=":y_0_0", side="changeLeft", before=None, after="authority")
        with self.assertRaises(ValueError):
            concert_forks.patch(self.source, self.map / "out.gz", [change])
        with self.assertRaises(ValueError):
            concert_forks.verify(self.source, self.source, [change])


if __name__ == "__main__":
    unittest.main()
