import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from micro import stats


class StatsTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        self.write(
            "summary",
            """<summary>
          <step time="0" teleports="0" running="1" halting="0"/>
          <step time="60" teleports="2" running="5" halting="2"/>
          <step time="120" teleports="3" running="1" halting="0"/>
        </summary>""",
        )
        self.write(
            "detector",
            """<detector>
          <interval id="inbound_1" begin="0.0" end="3600" nVehContrib="401" nVehEntered="490"/>
          <interval id="inbound_2" begin="0" end="3600.00" nVehContrib="468"/>
          <interval id="outbound_1" begin="0" end="3600" nVehContrib="521"/>
          <interval id="inbound_1" begin="3600" end="5000" nVehContrib="11"/>
        </detector>""",
        )
        self.write("collision", '<collisions><collision time="4"/></collisions>')
        self.write("trips", "<tripinfos/>")

    def write(self, name, text):
        (self.path / (name + ".xml")).write_text(text, encoding="utf-8")

    def test_first_hour_sum_across_lanes_then_compare_to_separate_periods(self):
        m = stats.analyze(self.path)
        self.assertEqual(m["inbound"], 869)
        self.assertEqual(m["outbound"], 521)
        self.assertEqual(m["outbound_geh"], 0)
        self.assertEqual(m["inbound_holdout_geh"], 0)
        self.assertEqual(m["outbound_holdout_error"], -76.875)
        self.assertAlmostEqual(m["outbound_holdout_error_pct"], -100 * 76.875 / 597.875)
        self.assertEqual((m["teleports"], m["collisions"]), (3, 1))
        self.assertEqual((m["peak_running"], m["peak_halting"]), (5, 2))
        self.assertIsNone(m["speed_kmh"])
        json.dumps(m, allow_nan=False)

    def test_exclude_unfinished_and_planned_stops_from_speed(self):
        self.write(
            "trips",
            """<tripinfos>
          <tripinfo id="a" depart="5" arrival="25" duration="20" stopTime="10" routeLength="100"
            timeLoss="4" waitingTime="2" departDelay="0"/>
          <tripinfo id="b" depart="3" arrival="33" duration="30" stopTime="0" routeLength="150"
            timeLoss="8" waitingTime="4" departDelay="2"/>
          <tripinfo id="c" depart="1" arrival="-1" duration="199" timeLoss="10" departDelay="1"/>
          <tripinfo id="d" depart="-1" arrival="-1" departDelay="-1"/>
        </tripinfos>""",
        )
        m = stats.analyze(self.path)
        self.assertEqual((m["departed"], m["arrived"], m["unfinished"]), (3, 2, 1))
        self.assertEqual((m["delayed_departures"], m["depart_delay_s"]), (2, 1))
        self.assertEqual((m["speed_kmh"], m["waiting_s"], m["time_loss_s"]), (22.5, 3, 6))
        self.assertEqual(m["depart_delay_gt_1s"], 1)

    def test_whole_person_means_sum_stages_and_exclude_unfinished(self):
        self.write(
            "trips",
            """<tripinfos>
          <personinfo id="p1" depart="1">
            <walk depart="1" arrival="14" duration="13" timeLoss="3"/>
            <ride depart="24" arrival="32" waitingTime="10"/>
            <walk depart="32" arrival="34" timeLoss="1"/>
          </personinfo>
          <personinfo id="p2" depart="1">
            <walk depart="1" arrival="3" duration="2"/>
            <ride depart="-1" arrival="-1" waitingTime="140"/>
          </personinfo>
        </tripinfos>""",
        )
        m = stats.analyze(self.path)
        self.assertEqual((m["persons"], m["persons_arrived"]), (2, 1))
        self.assertEqual((m["walk_s"], m["person_wait_s"], m["walk_loss_s"]), (15, 10, 4))
        self.assertEqual((m["walk_p95_s"], m["person_wait_p95_s"]), (15, 10))
        self.assertEqual((m["pickup_s"], m["pickup_p95_s"], m["pickup_max_s"]), (23, 23, 23))
        self.assertEqual(m["peak_waiters"], 2)
        self.assertIsNone(m["peak_north_waiters"])
        self.assertIsNone(m["south_wait_s"])

    def test_pickup_peaks_are_simultaneous_and_include_loading_until_taxi_departure(self):
        self.write(
            "routes",
            """<routes>
          <person id="a"><walk busStop="N"/><ride lines="t0"/></person>
          <person id="b"><walk busStop="N"/><ride lines="t0"/></person>
          <person id="c"><walk busStop="N"/><ride lines="t1"/></person>
          <person id="d"><walk busStop="S"/><ride lines="t2"/></person>
          <person id="e"><walk busStop="S"/><ride lines="t3"/></person>
        </routes>""",
        )
        self.write(
            "trips",
            """<tripinfos>
          <personinfo id="a" depart="0"><walk depart="0" arrival="5"/>
            <ride vehicle="t0" depart="20" arrival="30" waitingTime="15"/></personinfo>
          <personinfo id="b" depart="0"><walk depart="0" arrival="10"/>
            <ride vehicle="t0" depart="20" arrival="30" waitingTime="10"/></personinfo>
          <personinfo id="c" depart="0"><walk depart="0" arrival="20"/>
            <ride vehicle="t1" depart="25" arrival="35" waitingTime="5"/></personinfo>
          <personinfo id="d" depart="0"><walk depart="0" arrival="20"/>
            <ride vehicle="t2" depart="30" arrival="40" waitingTime="10"/></personinfo>
          <personinfo id="e" depart="0"><walk depart="0" arrival="21"/>
            <ride vehicle="t3" depart="33" arrival="43" waitingTime="12"/></personinfo>
        </tripinfos>""",
        )
        m = stats.analyze(self.path)
        self.assertEqual((m["peak_north_waiters"], m["peak_south_waiters"]), (2, 2))
        self.assertEqual(m["peak_waiters"], 3)
        self.assertEqual((m["north_wait_s"], m["south_wait_s"]), (10, 11))

    def test_cutoff_counts_waiters_but_averages_only_observed_taxi_departures(self):
        self.write(
            "routes",
            """<routes>
          <person id="a"><walk busStop="S"/><ride lines="t0"/></person>
          <person id="b"><walk busStop="S"/><ride lines="t1"/></person>
          <person id="c"><walk busStop="N"/><ride lines="t2"/></person>
        </routes>""",
        )
        self.write(
            "trips",
            """<tripinfos>
          <personinfo id="a"><walk arrival="5"/><ride depart="-1" arrival="-1"/></personinfo>
          <personinfo id="b"><walk arrival="10"/><ride depart="13" arrival="-1"/></personinfo>
          <personinfo id="c"><walk arrival="-1"/></personinfo>
        </tripinfos>""",
        )
        m = stats.analyze(self.path)
        self.assertEqual((m["peak_north_waiters"], m["peak_south_waiters"]), (0, 2))
        self.assertEqual(m["south_wait_s"], 3)
        self.assertIsNone(m["north_wait_s"])
        self.assertIsNone(m["person_wait_s"])

    def test_stopinfo_can_recover_side_without_routes_and_zero_wait_does_not_queue(self):
        self.write(
            "stops",
            """<stops><stopinfo id="t0" busStop="N" started="5" ended="14"/>
          <stopinfo id="t1" busStop="S" started="6" ended="15"/></stops>""",
        )
        self.write(
            "trips",
            """<tripinfos>
          <personinfo id="a"><walk arrival="9"/><ride vehicle="t0" depart="14" arrival="-1"/></personinfo>
          <personinfo id="b"><walk arrival="15"/><ride vehicle="t1" depart="15" arrival="-1"/></personinfo>
        </tripinfos>""",
        )
        m = stats.analyze(self.path)
        self.assertEqual((m["peak_north_waiters"], m["peak_south_waiters"]), (1, 0))
        self.assertEqual((m["north_wait_s"], m["south_wait_s"]), (5, 0))

    def test_partial_hour_cannot_pass_as_hourly_volume(self):
        self.write(
            "detector",
            '<detector><interval id="inbound_1" begin="0" end="900" nVehContrib="100"/></detector>',
        )
        m = stats.analyze(self.path)
        for k in ("inbound", "inbound_geh", "outbound", "outbound_holdout_error"):
            self.assertIsNone(m[k])

    def test_final_statistics_take_precedence_over_sampled_counters(self):
        self.write(
            "statistics",
            """<statistics>
          <performance end="5000"/>
          <teleports total="5" jam="4" yield="1" wrongLane="0"/>
          <safety emergencyStops="2" collisions="1"/>
          <persons jammed="7"/>
          <personTeleports total="3"/>
        </statistics>""",
        )
        m = stats.analyze(self.path)
        self.assertEqual((m["teleports"], m["jam_teleports"]), (5, 4))
        self.assertEqual((m["person_teleports"], m["person_jams"], m["emergency_stops"]), (3, 7, 2))
        self.assertIsNone(m["peak_minute_waiting"])

    def test_lane_waiting_uses_simultaneous_complete_minutes_only(self):
        self.write(
            "lanes",
            """<meandata>
          <interval begin="0" end="60">
            <edge><lane waitingTime="120" occupancy="12.2"/></edge>
            <edge><lane waitingTime="30" occupancy="20"/></edge>
          </interval>
          <interval begin="60" end="120"><edge><lane waitingTime="90" occupancy="30"/></edge></interval>
          <interval begin="120" end="122"><edge><lane waitingTime="200" occupancy="85"/></edge></interval>
        </meandata>""",
        )
        m = stats.analyze(self.path)
        self.assertEqual(m["peak_minute_waiting"], 2.5)
        self.assertEqual(m["peak_lane_occupancy_pct"], 30)

    def test_stderr_only_walker_conflicts_are_separate_from_xml_vehicle_collisions(self):
        self.assertIsNone(stats.analyze(self.path)["person_collision_warnings"])
        (self.path / "messages.log").write_text(
            "Warning: Collision of person 'p76_0' and person 'p76_1', lane=':J_c0_0', time=899.00.\n"
            "Warning: Vehicle 't110' collision with person 'p101_0', lane=':J_0_0', time=1138.50, stage=events.\n"
            "Warning: Vehicle 'b' collision with vehicle 'c'.\n"
            "Warning: Person 'p76_0' is jammed.\n",
            encoding="utf-8",
        )
        self.write(
            "collision",
            """<collisions>
          <collision type="crossing" collider="t110" victim="p101_0" time="1138.50"/>
          <collision type="junction" collider="b" victim="c" time="1189"/>
        </collisions>""",
        )
        m = stats.analyze(self.path)
        self.assertEqual(m["person_collision_warnings"], 1)
        self.assertEqual(m["vehicle_person_warnings"], 1)
        self.assertEqual(m["vehicle_person_collisions"], 1)
        self.assertEqual(m["collisions"], 2)
