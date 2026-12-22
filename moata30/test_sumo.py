"""Run manually in the installed environment. Small synthetic grid, no OSM download."""
import csv
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from experiment import ROOT, Roads, prepare_pair, run_pair


class SumoIntegration(unittest.TestCase):
    def test_pair_on_grid(self):
        cfg = json.loads((ROOT / "settings.json").read_text(encoding="utf-8"))
        cfg.update(local_xy_origin=[4000, 4000], curb_search_m=800,
                   demand_counts=[18, 6, 4, 2], destinations=[[1200, 5000, 30]],
                   supplies={"normal": 30}, background_per_hour={"normal": 180})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            net = root / "test.net.xml"
            subprocess.run(["netgenerate", "--grid", "--grid.number", "17",
                            "--grid.length", "500", "-o", str(net)], check=True)
            roads = Roads(net, cfg)
            folders, output = prepare_pair(root, cfg, roads, net, {"map": "test-grid"},
                                           11, "concentrated", "normal", "normal")
            result = run_pair(folders, output, cfg)
            self.assertTrue(output.exists())
            for name, folder in folders.items():
                self.assertEqual(result[name]["arrivals"], 30)
                self.assertEqual(result[name]["remaining"], 0)
                with (folder / "zones_1min.csv").open() as f:
                    rows = list(csv.DictReader(f))
                self.assertEqual(len(rows), 180 * 3)
                self.assertTrue(all(r["max_jam_m"] for r in rows))
                self.assertEqual(sum(int(r["pickups"]) for r in rows), 30)


if __name__ == "__main__":
    unittest.main()
