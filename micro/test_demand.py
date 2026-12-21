"""Run with python3 -m unittest micro.test_demand."""

import unittest

if __package__:
    from .demand import Party, _arrivals, _assign, demand
else:
    from demand import Party, _arrivals, _assign, demand


class DemandTest(unittest.TestCase):
    def test_policies_preserve_all_arrivals_and_initial_preferences(self):
        for seed, count in ((7, 500), (17, 1000), (3, 501), (5, 1)):
            parties = _arrivals(seed, count, 0.6)
            a, b, c = (demand(seed, count, k, 0.6) for k in "ABC")
            self.assertEqual(a, demand(seed, count, "A", 0))
            self.assertEqual(len(a), len(parties))
            self.assertEqual([g["parties"] for g in b], [g["parties"] for g in c])
            for groups in (a, b, c):
                self.assertEqual(sum(g["size"] for g in groups), count)
                self.assertEqual([g["id"] for g in groups], list(range(len(groups))))
                self.assertEqual(
                    sorted(j for g in groups for j in g["parties"]), list(range(len(parties)))
                )
                self.assertEqual(
                    [g["release"] for g in groups], sorted(g["release"] for g in groups)
                )
                for g in groups:
                    members = [parties[i] for i in g["parties"]]
                    times = [p.release for p in members for _ in range(p.size)]
                    self.assertEqual(g["departures"], times)
                    self.assertEqual(g["size"], len(times))
                    self.assertTrue(1 <= g["size"] <= 4)
                    self.assertEqual(g["release"], min(times))
                    self.assertTrue(0 <= min(times) <= max(times) <= 3599)
                    self.assertLessEqual(max(times) - min(times), 120)
                    if groups is not c:
                        self.assertTrue(all(p.side == g["side"] for p in members))
                    if len(members) > 1:
                        self.assertTrue(all(p.optin and p.gender in ("M", "F") for p in members))
                        self.assertEqual(
                            len({(p.side, p.destination, p.gender) for p in members}), 1
                        )

    def test_window_is_from_first_request_and_no_chain_extension(self):
        base = Party(0, 1, "N", "M", "W", True)
        for incompatible in (
            base._replace(side="S"),
            base._replace(gender="F"),
            base._replace(gender="X"),
            base._replace(destination="E"),
            base._replace(optin=False),
            base._replace(size=4),
        ):
            for policy in "BC":
                self.assertEqual(len(_assign([base, incompatible], policy)), 2)
        for policy in "BC":
            groups = _assign([base._replace(release=t) for t in (0, 70, 120, 121)], policy)
            self.assertEqual([g["parties"] for g in groups], [[0, 1, 2], [3]])

    def test_balance_uses_past_reservations_only(self):
        # S is farther away. Only a queue of sufficient length can offset that walk.
        parties = [Party(0, 2, "S", "X", "E", False)] * 40
        groups = _assign(parties, "C")
        self.assertEqual(groups[0]["side"], "N")
        self.assertIn("S", [g["side"] for g in groups])
        self.assertEqual(groups[:25], _assign(parties[:25], "C"))
        self.assertEqual(groups, _assign(parties, "C"))

    def test_input_validation(self):
        for cfg in [
            (7, 0, "A", 0),
            (7, 1.5, "B", 0.5),
            (7, 500, "D", 0.5),
            (7, 500, "B", 1.1),
            (7, 500, "C", float("nan")),
        ]:
            with self.assertRaises(ValueError):
                demand(*cfg)


if __name__ == "__main__":
    unittest.main()
