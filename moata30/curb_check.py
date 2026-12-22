"""Isolated SUMO parking check from the 30 km experiment appendix."""

import json
from pathlib import Path
import subprocess
import tempfile
import xml.etree.ElementTree as ET


def run_case(folder, slots):
    folder.mkdir()
    # Keep the downstream end fixed and allow 10 m per parking space.
    (folder / "curb.add.xml").write_text(f"""<additional>
    <parkingArea id="A" lane="A1B1_0" startPos="{190 - 10 * slots}" endPos="190"
                 roadsideCapacity="{slots}" onRoad="false"/>
    <laneAreaDetector id="in_A" lane="A1B1_0" pos="1" endPos="191"
                      period="1" file="queue.xml"/>
</additional>
""", encoding="utf-8")
    (folder / "test.rou.xml").write_text("""<routes>
    <route id="east" edges="A1B1 B1C1"/>
    <vehicle id="v1" route="east" depart="0"><stop parkingArea="A" duration="60"/></vehicle>
    <vehicle id="v2" route="east" depart="4"><stop parkingArea="A" duration="60"/></vehicle>
    <vehicle id="v3" route="east" depart="8"><stop parkingArea="A" duration="60"/></vehicle>
</routes>
""", encoding="utf-8")
    (folder / "test.sumocfg").write_text("""<configuration>
    <input>
        <net-file value="../test.net.xml"/>
        <route-files value="test.rou.xml"/>
        <additional-files value="curb.add.xml"/>
    </input>
    <time><step-length value="1"/><end value="300"/></time>
    <output>
        <tripinfo-output value="trips.xml"/>
        <tripinfo-output.write-unfinished value="true"/>
        <stop-output value="stops.xml"/>
    </output>
</configuration>
""", encoding="utf-8")
    subprocess.run(["sumo", "-c", "test.sumocfg", "--seed", "11",
                    "--no-step-log", "--log", "sumo.log"], cwd=folder, check=True)
    spans = sorted((float(stop.attrib["started"]), float(stop.attrib["ended"]),
                    stop.attrib["id"])
                   for stop in ET.parse(folder / "stops.xml").iter("stopinfo"))
    if [name for _, _, name in spans] != ["v1", "v2", "v3"]:
        raise AssertionError(f"Missing, duplicate or unordered stops: {spans}")
    peak = max(sum(a <= t < b for a, b, _ in spans) for t, _, _ in spans)
    # A brief halt during parking can trigger E2 even without a queue.
    jams = [float(i.attrib["maxJamLengthInMeters"])
            for i in ET.parse(folder / "queue.xml").iter("interval")]
    return {"slots": slots, "stops": spans, "peak_occupancy": peak,
            "max_jam_m": max(jams), "jam_seconds": sum(j > 0 for j in jams)}


def main():
    runs = Path(__file__).resolve().parent / "runs"
    runs.mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="curb-check-", dir=runs))
    print(f"Output: {root}", flush=True)
    subprocess.run(["netgenerate", "--grid", "--grid.number", "3", "--grid.length",
                    "250", "-o", "test.net.xml"], cwd=root, check=True)
    two, three = [run_case(root / f"slots-{n}", n) for n in (2, 3)]
    report = json.dumps([two, three], indent=2)
    (root / "comparison.json").write_text(report + "\n", encoding="utf-8")
    for result in (two, three):
        print(result)
        if result["peak_occupancy"] != result["slots"]:
            raise AssertionError("Expected all parking spaces to fill")
    if two["stops"][2][0] < min(end for _, end, _ in two["stops"][:2]) or two["max_jam_m"] <= 0:
        raise AssertionError("Expected v3 to queue until a space opens")
    if three["stops"][2][0] >= two["stops"][2][0]:
        raise AssertionError("Expected earlier v3 parking with three spaces")
    if three["jam_seconds"] >= two["jam_seconds"]:
        raise AssertionError("Expected fewer E2 jam intervals with three spaces")


if __name__ == "__main__":
    main()
