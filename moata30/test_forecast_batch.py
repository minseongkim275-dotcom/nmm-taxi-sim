"""Plan, resume, split and release. A fake job stands in for SUMO."""

import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from .forecast_lab import baseline, batch, config, contract, evaluate, offline, replay, split
from .test_forecast_ledger import CLOCK
from .test_forecast_quality import small_run


def spec(families=5, draws=2, policies=("P1",), **settings):
    rows = [dict(family=f"f{i}", cell="c", settings=dict(settings, attendance=1000 + i)) for i in range(families)]
    return dict(name="t", purpose="test", master_seed=700, draws=draws, policies=list(policies), families=rows)


class SplitTest(unittest.TestCase):
    def test_each_cell_is_divided_six_two_two_in_order(self):
        rows = [dict(family_id=f"{c}{i}", cell=c, order=i) for c in "ab" for i in range(10)]
        got = split.assign(rows)
        for c in "ab":
            self.assertEqual([got[f"{c}{i}"] for i in range(10)], ["train"] * 6 + ["validation"] * 2 + ["test"] * 2)

    def test_small_cells_never_split_one_family(self):
        self.assertEqual(set(split.assign([dict(family_id="x", cell="c", order=0)]).values()), {"train"})
        got = split.assign([dict(family_id=f"x{i}", cell="c", order=i) for i in range(3)])
        self.assertEqual(sorted(got.values()), ["test", "train", "validation"])

    def test_shared_origins_across_splits_are_reported(self):
        a = dict(run_id="1", family_id="f1", demand_group_id="d1", pair_id="p1", split="train")
        b = dict(run_id="2", family_id="f2", demand_group_id="d2", pair_id="p2", split="test")
        self.assertEqual(split.leaks([a, b]), [])
        for name in ("family_id", "demand_group_id", "pair_id"):
            self.assertEqual([x["key"] for x in split.leaks([a, dict(b, **{name: a[name]})])], [name])

    def test_nearly_copied_demand_is_reported(self):
        def world(shift):
            return [dict(request_s=100 * i + shift, headcount=1 + i % 3, preferred_zone_id="A",
                         destination=dict(edge=f"e{i}")) for i in range(20)]  # fmt: skip

        near = split.near_copies({"d1": ("train", world(0)), "d2": ("test", world(5))})
        self.assertEqual(len(near), 1)
        other = [dict(r, headcount=3, destination=dict(edge="z")) for r in world(33)]
        self.assertEqual(split.near_copies({"d1": ("train", world(0)), "d2": ("test", other)}), [])

    def test_repeated_demand_shares_one_weight(self):
        rows = [dict(run_id=str(i), demand_group_id="d", split="train") for i in range(4)]
        self.assertEqual(set(split.weights(rows).values()), {0.25})


class PlanTest(unittest.TestCase):
    def test_plan_is_repeatable_and_ids_carry_no_order(self):
        a, b = batch.plan(spec()), batch.plan(spec())
        self.assertEqual(a, b)
        jobs = a["jobs"]
        self.assertEqual(len(jobs), 10)
        self.assertEqual(len({j["run_id"] for j in jobs}), 10)
        self.assertNotEqual([j["run_id"] for j in jobs], sorted(j["run_id"] for j in jobs))
        for j in jobs:
            self.assertNotIn(str(j["seed"]), j["run_id"] + j["show_id"] + j["episode_id"])

    def test_policies_share_the_world_and_draws_share_the_split(self):
        p = batch.plan(spec(policies=("P0", "P1", "P2")))
        worlds, splits = {}, {}
        for j in p["jobs"]:
            worlds.setdefault(j["world_id"], set()).add(j["policy_id"])
            splits.setdefault(j["family_id"], set()).add(j["split"])
        self.assertTrue(all(v == {"P0", "P1", "P2"} for v in worlds.values()))
        self.assertTrue(all(len(v) == 1 for v in splits.values()))

    def test_reserved_seed_untrained_policy_and_bad_settings_are_refused(self):
        with self.assertRaises(ValueError):
            batch.plan(dict(spec(), master_seed=11, draws=1))
        with self.assertRaises(ValueError):
            batch.plan(spec(policies=("P1", "P3")))
        with self.assertRaises(ValueError):
            batch.plan(spec(taxis=-1))

    def test_presets_have_the_designed_size(self):
        self.assertEqual(len(batch.plan(batch.preset("pilot48"))["jobs"]), 48)
        self.assertEqual({k: len(batch.plan(batch.preset(k))["jobs"]) for k in ("policy", "scale")}, dict(policy=30, scale=24))
        seeds = {}
        for j in batch.plan(batch.preset("scale"))["jobs"]:
            seeds.setdefault(j["settings"]["traffic_scale"], set()).add(j["seed"])
        self.assertEqual(list(seeds.values()), [{7200, 7201, 7202, 7203}] * 6)
        first = batch.plan(batch.preset("first480"))
        self.assertEqual(len(first["jobs"]), 480)
        count = {s: len({j["family_id"] for j in first["jobs"] if j["split"] == s}) for s in ("train", "validation", "test")}
        self.assertEqual(count, dict(train=72, validation=24, test=24))

    def test_every_split_sees_every_condition_evenly(self):
        rows = {j["family_id"]: j for j in batch.plan(batch.preset("first480"))["jobs"]}.values()
        values = dict(taxis=(40, 60, 80, 100, 120), traffic_scale=(0.35, 0.5, 0.65), usage_rate=(0.01, 0.015, 0.025),
                      actual_end_offset_s=(0, 0, 300, 600))  # fmt: skip
        for name, levels in values.items():
            for s in ("train", "validation", "test"):
                got = [j["settings"][name] for j in rows if j["split"] == s]
                for v in levels:
                    self.assertLessEqual(abs(got.count(v) - len(got) * levels.count(v) / len(levels)), 1, (name, s, v))


class RunTest(unittest.TestCase):
    def setUp(self):
        self.keep = tempfile.TemporaryDirectory()
        self.root = Path(self.keep.name)
        self.addCleanup(self.keep.cleanup)
        self.calls = []

    def job(self, fail=()):
        """Writes what a finished attempt leaves, or fails as asked."""

        def work(folder, job, attempt):
            self.calls.append((job["run_id"], attempt.name))
            attempt.mkdir(parents=True)
            kind = fail.pop(0) if fail else None
            if kind:
                return dict(status="failed", kind=kind, error="x")
            (attempt / "a.txt").write_text(job["run_id"])
            return dict(status="done", physical_ok=True, train_ok=True, policy_ok=True, issues=[], train_issues=[], normalized_sha256="n", wall_s=1)

        return work

    def test_a_large_plan_needs_an_explicit_switch(self):
        folder = batch.create(self.root, batch.preset("first480"))
        with self.assertRaises(ValueError):
            batch.execute(folder, job=self.job())
        self.assertEqual(self.calls, [])

    def test_resume_skips_finished_runs_and_repeats_broken_ones(self):
        folder = batch.create(self.root, spec(3, 1))
        batch.execute(folder, job=self.job(), limit=2)
        self.assertEqual(len(self.calls), 2)
        batch.execute(folder, job=self.job())
        self.assertEqual(len(self.calls), 3)
        run_id = self.calls[0][0]
        done = batch.finished(folder, run_id)
        (folder / "runs" / run_id / done["attempt"] / "a.txt").write_text("changed")
        batch.execute(folder, job=self.job())
        self.assertEqual(self.calls[3][0], run_id)
        self.assertEqual(self.calls[3][1], "attempt-2")
        self.assertEqual(len(batch.status(folder)["done"]), 3)

    def test_transient_errors_retry_twice_and_are_kept(self):
        folder = batch.create(self.root, spec(1, 1))
        batch.execute(folder, job=self.job(["TRANSIENT"] * 5))
        self.assertEqual([a for _, a in self.calls], ["attempt-1", "attempt-2", "attempt-3"])
        self.assertEqual(len(batch.status(folder)["failed"]), 1)
        self.assertEqual(len(list((folder / "runs" / self.calls[0][0]).glob("attempt-*"))), 3)

    def test_one_broken_run_does_not_stop_others_but_a_wrong_map_does(self):
        folder = batch.create(self.root, spec(3, 1))
        batch.execute(folder, job=self.job(["RUN"]))
        self.assertEqual([len(batch.status(folder)[k]) for k in ("done", "failed")], [2, 1])
        folder = batch.create(self.root / "b", spec(3, 1))
        with self.assertRaises(batch.Stop):
            batch.execute(folder, job=self.job(["FATAL"]))

    def test_an_existing_batch_is_never_overwritten_by_another_plan(self):
        batch.create(self.root, spec(2, 1))
        batch.create(self.root, spec(2, 1))
        with self.assertRaises(ValueError):
            batch.create(self.root, spec(3, 1))


def write_tables(folder, run):
    from .forecast_lab import dataset

    tables = dataset.build(run)
    batch.write_tables(folder, tables)
    return tables


class ReplayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.keep = tempfile.TemporaryDirectory()
        cls.root = Path(cls.keep.name)
        run = small_run()
        cls.tables = write_tables(cls.root / "all", run)
        batch.write_csv(cls.root / "all/entrances.csv", run.entrances, ["zone_id", "entrance_id", "free_flow_seconds"])
        cls.inputs = cls.root / "inputs"
        cls.inputs.mkdir()
        for name in ("zone_inputs.csv", "entrance_inputs.csv", "context.csv", "input_quality.csv", "entrances.csv"):
            (cls.inputs / name).write_bytes((cls.root / "all" / name).read_bytes())

    @classmethod
    def tearDownClass(cls):
        cls.keep.cleanup()

    def test_replay_needs_only_the_input_folder_and_never_shows_the_future(self):
        seen = []

        def spy(current, history, roads, as_of):
            seen.append(as_of)
            for rows in (current, history, roads):
                self.assertTrue(all(r["bucket_at"] <= as_of for r in rows))
            self.assertFalse(any(k.startswith("y_") for r in history + roads for k in r))
            return []

        replay.run(self.inputs, spy)
        self.assertEqual(seen, sorted(seen))
        self.assertGreaterEqual(len(seen), 60)

    def test_baseline_scores_equal_a_hand_calculation(self):
        rows = replay.run(self.inputs, replay.baseline_model(self.inputs))
        scores = evaluate.score(self.root / "all", rows)
        got = next(s for s in scores if s["target"] == "new_people" and s["horizon_min"] == 5 and s["place"] == "B" and s["slice"] == "all")
        truth = [r for r in self.tables["zone_targets.csv"] if r["zone_id"] == "B"]
        errors = [abs(r["new_people_5m"] - r["y_new_people_5m"]) for r in truth]
        self.assertAlmostEqual(got["MAE"], sum(errors) / 60)
        self.assertEqual([got[k] for k in ("n_expected", "n_truth", "n_pred", "n_scored")], [60, 60, 60, 60])

    def test_skipping_hard_minutes_lowers_coverage_not_the_error_only(self):
        rows = [r for r in replay.run(self.inputs, replay.baseline_model(self.inputs)) if r["zone_id"] != "B"]
        got = [s for s in evaluate.score(self.root / "all", rows) if s["place"] == "B" and s["target"] == "new_people" and s["slice"] == "all"]
        self.assertTrue(all(s["pred_missing_rate"] == 1 and s["MAE"] is None and s["n_truth"] for s in got))

    def test_sealed_output_shows_a_changed_past(self):
        out = self.root / "sealed.jsonl"
        replay.run(self.inputs, replay.baseline_model(self.inputs), out)
        self.assertTrue(replay.sealed(out))
        lines = out.read_text().splitlines()
        lines[3] = lines[3].replace('"waiting_people":', '"waiting_people":1', 1)
        out.write_text("\n".join(lines) + "\n")
        self.assertFalse(replay.sealed(out))

    def test_kit_replays_and_scores_with_the_system_python_alone(self):
        baseline.copy_kit(self.root / "kit")
        run = lambda *a: subprocess.run(
            ["/usr/bin/python3" if sys.platform != "win32" else sys._base_executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(self.root / 'kit')!r}); "
             "from moata_e_kit.offline import main; sys.exit(main(sys.argv[1:]))", *map(str, a)],
            capture_output=True, text=True, cwd=self.root,
        )  # fmt: skip
        r = run("replay", "--inputs", self.inputs, "--output", self.root / "p.jsonl")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = run("score", "--labels", self.root / "all", "--predictions", self.root / "p.jsonl", "--output", self.root / "s.csv")
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(self.root / "s.csv") as f:
            self.assertGreater(len(list(csv.DictReader(f))), 10)


class ReleaseTest(unittest.TestCase):
    def test_blind_answers_stay_out_of_the_public_folders(self):
        with tempfile.TemporaryDirectory() as keep:
            root = Path(keep)
            folder = batch.create(root, spec(5, 1))

            def work(_, job, attempt):
                run = small_run()
                run.ids = {k: job[k] for k in ("scenario_id", "run_id", "show_id")}
                for p in run.passages:
                    p.pop("scenario_id", None)
                write_tables(attempt / "data", run)
                batch.write_csv(attempt / "data/entrances.csv", run.entrances, ["zone_id", "entrance_id", "free_flow_seconds"])
                ok = job["split"] != "validation"
                return dict(status="done", physical_ok=ok, train_ok=ok, policy_ok=ok, issues=[] if ok else ["COLLISION"],
                            train_issues=[] if ok else ["TAXI_COLLISION"], counts=dict(collision=2), normalized_sha256=job["run_id"],
                            demand_group_id=job["world_id"], pair_id=job["world_id"], wall_s=1)  # fmt: skip

            batch.execute(folder, job=work)
            with patch.object(batch, "demand", lambda folder, row: [dict(request_s=hash(row["run_id"]) % 5000 + 100 * i, headcount=1, preferred_zone_id="A", destination=dict(edge=row["run_id"])) for i in range(9)]):
                out = batch.release(folder)
                with self.assertRaises(ValueError):
                    batch.release(folder)
            self.assertTrue((out / "COMPLETE.json").is_file())
            manifest = json.loads((out / "manifest.json").read_text())
            self.assertEqual(manifest["contract_version"], contract.VERSION)
            self.assertEqual(manifest["excluded_runs"][0]["issues"], ["TAXI_COLLISION"])
            self.assertEqual(manifest["excluded_runs"][0]["collisions"], 2)
            self.assertEqual(set(manifest["collisions"].values()), {2})
            train = {p.relative_to(out / "train").as_posix() for p in (out / "train").rglob("*.csv")}
            self.assertTrue({"zone_minutes.csv", "zone_targets.csv", "entrance_passages.csv", "entrance_targets.csv",
                             "zone_inputs.csv", "labels/zone.csv", "label_quality.csv"} <= train)  # fmt: skip
            for path in (out / "evaluation_private").rglob("*.csv"):
                self.assertIn("private", path.parts[-3] + path.parts[-2])
            text = (out / "manifest.json").read_text() + (out / "splits.csv").read_text()
            for job in batch.read(folder / "plan.json")["jobs"]:
                self.assertNotIn(f'"seed": {job["seed"]}', text)
            for row in contract.read_csv(out / "files.csv"):
                self.assertEqual(batch.sha256(out / row["path"]), row["sha256"])


class CompareTest(unittest.TestCase):
    def test_metrics_keep_failures_in_the_denominator(self):
        run = small_run()
        m = evaluate.dispatch(run.events, run.config, 6000, dict(approach=1000.0, staging=0.0, returning=0.0, occupied=0.0))
        calls = [e for e in run.events if e["event_type"] == "requested" and 900 < e["sim_s"] <= 4500]
        self.assertEqual(m["people"], sum(e["headcount"] for e in calls))
        self.assertLess(m["boarded_15m_rate"], 1)
        self.assertEqual(m["people"], sum(m["outcomes"].values()))

    def test_pairs_average_inside_a_family_first(self):
        rows = [dict(family_id=f, pair_id=p, policy_id=k, policy_ok=p != 5, metrics=dict(x=v))
                for f, p, k, v in (("a", 1, "P0", 1), ("a", 1, "P1", 3), ("a", 2, "P0", 1), ("a", 2, "P1", 5),
                                   ("b", 3, "P0", 0), ("b", 3, "P1", 1), ("c", 4, "P0", 0), ("d", 5, "P0", 0), ("d", 5, "P1", 9))]  # fmt: skip
        got = evaluate.pairs(rows, "P1", "P0", ["x"])
        self.assertEqual(got["x"]["families"], dict(a=3.0, b=1.0))
        self.assertEqual(got["x"]["mean"], 2.0)
        self.assertEqual(got["missing_pairs"], [4, 5])
        self.assertEqual((got["x"]["worlds"], round(got["x"]["worlds_mean"], 3)), (3, 2.333))
        self.assertEqual(evaluate.pairs(rows[:4], "P1", "P0", ["x"])["x"]["ci95"], None)
        self.assertEqual(evaluate.pairs(rows[:4], "P1", "P0", ["x"])["x"]["worlds_ci95"], [2, 4])


if __name__ == "__main__":
    unittest.main()
