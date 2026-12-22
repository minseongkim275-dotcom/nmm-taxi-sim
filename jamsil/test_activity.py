"""Unit tests using synthetic OSM snippets and a simple metric projection."""

import json
import unittest
from xml.etree import ElementTree as ET

from . import activity


class GridNet:
    def __init__(self, x=0, y=0):
        self.offset = x, y

    def convertLonLat2XY(self, lon, lat):
        return (
            self.offset[0] + (lon - 127.0441) * 100000,
            self.offset[1] + (lat - 37.4929) * 100000,
        )


class ActivityTests(unittest.TestCase):
    def test_residential_and_late_commercial_have_opposite_bias_and_bounded_weights(self):
        out, into = activity.weights({"housing": 12})
        self.assertGreater(into, out)
        out, into = activity.weights({"dining": 12})
        self.assertGreater(out, into)
        self.assertEqual(activity.weights({}), (1, 1))
        for weight in activity.weights({"dining": 100000, "housing": 100000}):
            self.assertTrue(1 <= weight <= 4)

    def test_one_class_per_feature_and_no_personal_fields(self):
        root = ET.fromstring("""
            <osm>
              <node id="1" lon="127.0442" lat="37.4930">
                <tag k="amenity" v="restaurant"/><tag k="building" v="commercial"/>
                <tag k="name" v="private-name"/><tag k="phone" v="private-number"/>
              </node>
              <node id="2" lon="127.0444" lat="37.4935"><tag k="shop" v="convenience"/></node>
              <node id="3" lon="127.0447" lat="37.4937"><tag k="shop" v="vacant"/></node>
              <node id="4" lon="127.0441" lat="37.6000"><tag k="amenity" v="bar"/></node>
              <node id="5" lon="127.0445" lat="37.4938"><tag k="building" v="construction"/></node>
            </osm>""")
        grid = activity.aggregate(root, GridNet())
        self.assertEqual(grid["cells"], [[0, 0, {"dining": 1, "shop": 1}]])
        self.assertNotIn("private", json.dumps(grid))

    def test_closed_ways_have_one_representative_point_and_open_or_incomplete_ways_are_skipped(
        self,
    ):
        root = ET.fromstring("""
            <osm>
              <node id="1" lon="127.0442" lat="37.4930"/>
              <node id="2" lon="127.0465" lat="37.4930"/>
              <node id="3" lon="127.0465" lat="37.4939"/>
              <way id="7"><nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="1"/>
                <tag k="building" v="apartments"/></way>
              <way id="8"><nd ref="1"/><nd ref="2"/><nd ref="3"/>
                <tag k="building" v="commercial"/></way>
              <way id="9"><nd ref="1"/><nd ref="2"/><nd ref="10"/><nd ref="1"/>
                <tag k="building" v="office"/></way>
            </osm>""")
        grid = activity.aggregate(root, GridNet())
        self.assertEqual(grid["cells"], [[1, 0, {"apartments": 1}]])
        self.assertEqual(
            activity.lookup(GridNet(10, 30), grid)(180, 60), activity.weights({"apartments": 1})
        )

    def test_lookup_projects_anchor_once_and_uses_floor_for_negative_coordinates(self):
        net = GridNet(15, -25)
        grid = {"anchor": [127.0441, 37.4929], "size_m": 150, "cells": [[0, 0, {"dining": 5}]]}
        at = activity.lookup(net, grid)
        self.assertEqual(at(15, -25), activity.weights({"dining": 5}))
        self.assertEqual(at(14.999, -25), (1, 1))
        self.assertEqual(at(165, -25), (1, 1))
