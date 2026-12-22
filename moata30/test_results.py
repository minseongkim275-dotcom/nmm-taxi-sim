"""Small SUMO output fixtures, runnable with only Python 3.9+."""
import csv
import json
import tempfile
import unittest
from pathlib import Path

from results import compare, summarize


class ResultsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = dict(warmup_s=60, demand_s=240, tail_s=600,
                        service_s=30, zones={"A": {}, "B": {}, "C": {}})
        self.write("assignments.csv", """request_id,request_s,gate,status,taxi_id,zone,plan_s,walk_s,walk_arrival_s,reserved_s,depart_s
r1,119,A,assigned,t1,B,120,120,240,240,150
r2,120,C,assigned,t2,C,120,120,240,240,120
r3,150,A,unassigned,,,,,,,
r4,161,C,assigned,t4,C,165,120,285,285,180
""")
        self.write("queue.xml", """<detector>
          <interval id="in_B" begin="60" end="120"
                    maxJamLengthInMeters="17.1" maxJamLengthInVehicles="3"/>
          <interval id="in_A" begin="120" end="180"
                    maxJamLengthInMeters="8.1" maxJamLengthInVehicles="2"/>
        </detector>""")
        self.write("stops.xml", """<stops>
          <stopinfo id="t1" parkingArea="B" started="261" ended="315"/>
          <stopinfo id="t2" parkingArea="C" started="320" ended="360"/>
          <stopinfo id="background" started="100" ended="130"/>
        </stops>""")
        self.write("trips.xml", """<tripinfos>
          <tripinfo id="background" depart="90" arrival="200"/>
          <tripinfo id="t1" depart="170" departDelay="20" arrival="850" vaporized=""/>
          <tripinfo id="t2" depart="150" departDelay="30" arrival="-1"/>
        </tripinfos>""")
        self.write("summary.xml", """<summary>
          <step time="0" teleports="0"/>
          <step time="700" teleports="2"/>
          <step time="899" teleports="2"/>
        </summary>""")

    def write(self, name, body):
        (self.root / name).write_text(body, encoding="utf-8")

    def read(self, name):
        with (self.root / name).open(encoding="utf-8", newline="") as f:
            return {(int(r["time_s"]), r["zone"]): r for r in csv.DictReader(f)}

    def test_unfinished_and_teleports(self):
        m = summarize(self.root, self.cfg)
        self.assertEqual(m, json.loads((self.root / "metrics.json").read_text()))
        self.assertEqual(m["requests"], 4)
        self.assertEqual(m["unassigned"], 1)
        self.assertEqual(m["pickups"], 2)
        self.assertEqual(m["remaining"], 2)
        self.assertEqual(m["arrivals"], 1)
        self.assertEqual(m["unfinished"], 2)
        self.assertEqual(m["not_inserted"], 1)
        self.assertEqual(m["teleports"], 2)  # cumulative, not summed
        self.assertEqual(m["pickups_5min"], 1)  # exit exactly at t=360 in next minute
        self.assertEqual(m["pickups_10min"], 2)
        self.assertIsNone(m["pickups_30min"])
        self.assertEqual(m["p95_request_to_exit_s"], 240)
        self.assertEqual(m["p95_depart_delay_s"], 30)
        self.assertEqual(m["max_jam_m"], 17.1)
        self.assertIsNone(m["max_jam_by_zone_m"]["C"])

    def test_minute_snapshots_do_not_anticipate_assignments(self):
        self.write("run.json", '{"seed": 11, "policy": "spread", "pattern": "uniform"}')
        summarize(self.root, self.cfg)
        rows = self.read("zones_1min.csv")
        self.assertEqual(len(rows), 15 * 3)
        self.assertEqual(rows[120, "A"]["pending_at_gate"], "1")
        self.assertEqual(rows[120, "B"]["walking"], "0")
        self.assertEqual(rows[180, "B"]["walking"], "1")
        self.assertEqual(rows[180, "A"]["new_requests_at_gate"], "1")
        self.assertEqual(rows[300, "B"]["waiting_at_zone"], "1")
        self.assertEqual(rows[300, "B"]["occupied_lower_bound"], "1")
        self.assertEqual(rows[360, "B"]["pickups"], "1")
        self.assertEqual(rows[420, "C"]["pickups"], "1")
        self.assertEqual(sum(int(r["pickups"]) for r in rows.values()), 2)
        future = self.read("forecast.csv")
        self.assertEqual(future[120, "A"]["seed"], "11")
        self.assertEqual(future[120, "A"]["policy"], "spread")
        self.assertNotIn("occupied_lower_bound", future[300, "B"])
        for (t, zone), r in future.items():
            self.assertEqual(r["target_5min"], rows.get((t+300, zone), {}).get("unboarded", ""))
            self.assertEqual(r["target_10min"], rows.get((t+600, zone), {}).get("unboarded", ""))
        self.assertEqual(future[300, "B"]["target_5min"], "0")
        self.assertEqual(future[900, "B"]["target_5min"], "")

    def test_zero_exits_and_signed_differences(self):
        spread = summarize(self.root, self.cfg)
        self.write("stops.xml", "<stops/>")
        nearest = summarize(self.root, self.cfg)
        self.assertIsNone(nearest["p95_request_to_exit_s"])
        changes = compare(nearest, spread)
        self.assertIsNone(changes["p95_request_to_exit_s"])
        self.assertEqual(changes["pickups"], 2)
        self.assertEqual(changes["remaining"], -2)
        self.assertEqual(changes["max_jam_by_zone_m"]["B"], 0)

    def test_reject_duplicate_taxi(self):
        contents = (self.root / "assignments.csv").read_text()
        self.write("assignments.csv", contents.replace("t4", "t1"))
        with self.assertRaisesRegex(ValueError, "duplicate assigned taxi"):
            summarize(self.root, self.cfg)

    def test_truncated_summary_does_not_create_labels(self):
        self.write("summary.xml", '<summary><step time="419" teleports="0"/></summary>')
        with self.assertRaisesRegex(ValueError, "stopped before"):
            summarize(self.root, self.cfg)
        self.assertFalse((self.root / "forecast.csv").exists())


if __name__ == "__main__":
    unittest.main()
