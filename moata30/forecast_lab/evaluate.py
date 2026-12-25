"""예측 점수와 배차 점수. 두 실험을 섞지 않는다. 표준 라이브러리만 쓴다."""

from collections import Counter
from math import ceil
from pathlib import Path
import random

from . import contract

SCORES = [
    "target", "horizon_min", "place", "slice", "n_runs", "n_expected", "n_truth", "n_pred", "n_scored", "MAE", "bias",
    "p90_abs_error", "truth_missing_rate", "pred_missing_rate",
]  # fmt: skip


def _p(values, q):
    values = sorted(values)
    return values[max(0, ceil(q * len(values)) - 1)] if values else None


def score(folder, rows):
    """folder: labels/ and label_quality.csv. rows: e_to_b predictions of the same shows."""
    folder = Path(folder)
    truth = {}
    for r in contract.read_csv(folder / "labels/zone.csv"):
        for kind in ("new", "waiting"):
            for h in contract.HORIZONS:
                truth[r["show_id"], r["zone_id"], r["bucket_at"], f"{kind}_people", h] = r[f"y_{kind}_people_{h}m"]
    for r in contract.read_csv(folder / "labels/entrance.csv"):
        for h in contract.HORIZONS:
            truth[r["show_id"], r["entrance_id"], r["bucket_at"], "travel_seconds", h] = r[f"y_travel_seconds_{h}m"]
    said = {}
    for r in rows:
        for f in r["forecasts"]:
            h = f["horizon_min"]
            said[r["show_id"], r["zone_id"], r["as_of"], "new_people", h] = f["new_request_people"]
            said[r["show_id"], r["zone_id"], r["as_of"], "waiting_people", h] = f["waiting_people"]
            for e in f["entrances"]:
                said[r["show_id"], e["entrance_id"], r["as_of"], "travel_seconds", h] = e["travel_seconds"]
    groups = {}
    for key, value in truth.items():
        show, place, _, target, h = key
        names = ["all"] if value is None or target == "travel_seconds" else ["all", "positive" if value else "zero"]
        for name in names:
            for where in (place, "ALL"):
                groups.setdefault((target, h, where, name), []).append((show, value, said.get(key)))
    result = []
    for (target, h, place, name), items in sorted(groups.items()):
        real = [(v, p) for _, v, p in items if v is not None]
        errors = [p - v for v, p in real if p is not None]
        result.append(
            dict(
                target=target, horizon_min=h, place=place, slice=name, n_runs=len({s for s, _, _ in items}),
                n_expected=len(items), n_truth=len(real), n_pred=sum(p is not None for _, _, p in items), n_scored=len(errors),
                MAE=sum(map(abs, errors)) / len(errors) if errors else None,
                bias=sum(errors) / len(errors) if errors else None,
                p90_abs_error=_p([abs(e) for e in errors], 0.9),
                truth_missing_rate=1 - len(real) / len(items),
                pred_missing_rate=1 - len(errors) / len(real) if real else None,
            )
        )  # fmt: skip
    return result


ENDED = dict(boarded="BOARDED", canceled="CANCELED", expired="EXPIRED", no_show="NO_SHOW", lost="LOST", ineligible="INELIGIBLE")


def dispatch(events, c, end_s, metres):
    """Service of everyone who first asked in the 60 minutes around the announced end."""
    first, last = c["plan_end_s"] - 900, c["plan_end_s"] + 2700
    calls, ended, arrived = {}, {}, {}
    for e in events:
        kind, name = e["event_type"], e["entity_id"]
        if kind == "requested" and first < e["sim_s"] <= last:
            calls[name] = e
        elif kind in ENDED:
            ended.setdefault(name, (ENDED[kind], e["sim_s"]))
        elif kind == "passenger_arrived":
            arrived[name] = e["sim_s"]
    outcomes, waits, curb, loss = Counter(), [], [], 0
    soon = seen = 0
    for name, call in calls.items():
        n, t = call["headcount"], call["sim_s"]
        what, at = ended.get(name, ("UNFINISHED", None))
        outcomes[what] += n
        if what == "BOARDED":
            waits += [at - t] * n
            if name in arrived:
                curb += [at - arrived[name]] * n
        if t + 900 <= end_s:
            seen += n
            quick = what == "BOARDED" and at - t <= 900
            soon += n * quick
            loss += n * (at - t if quick else 900)
    people = sum(outcomes.values())
    boarded = sum(e["headcount"] for n, e in calls.items() if ended.get(n, ("",))[0] == "BOARDED")
    empty = sum(metres.get(k, 0) for k in ("approach", "staging", "returning"))
    kinds = Counter(e["event_type"] for e in events)
    return dict(
        people=people, outcomes=dict(outcomes),
        unmatched_rate=outcomes["EXPIRED"] / people if people else None,
        boarded_15m_rate=soon / seen if seen else None,
        limited_wait_s=loss / seen if seen else None,
        wait_median_s=_p(waits, 0.5), wait_p95_s=_p(waits, 0.95), curb_wait_p95_s=_p(curb, 0.95),
        empty_km=empty / 1000, empty_km_per_person=empty / 1000 / boarded if boarded else None,
        recommended=kinds["recommended"], recommendation_accepted=kinds["recommendation_accepted"],
    )  # fmt: skip


def interval(values, draws):
    if len(values) < 2:
        return None
    rng = random.Random(1)
    boot = sorted(sum(rng.choices(values, k=len(values))) / len(values) for _ in range(draws))
    return [boot[int(0.025 * draws)], boot[int(0.975 * draws) - 1]]


def pairs(rows, policy, base, names, draws=2000):
    """policy − base in the same world, averaged inside each family, then over families."""
    worlds = {}
    for r in rows:
        worlds.setdefault(r["pair_id"], {})[r["policy_id"]] = r
    both = {p: w for p, w in worlds.items() if all(k in w and w[k]["policy_ok"] for k in (policy, base))}
    result = dict(missing_pairs=sorted(set(worlds) - set(both)))
    for name in names:
        families, each = {}, []
        for _, w in sorted(both.items()):
            a, b = w[policy]["metrics"][name], w[base]["metrics"][name]
            if a is not None and b is not None:
                families.setdefault(w[base]["family_id"], []).append(a - b)
                each.append(a - b)
        means = {f: sum(v) / len(v) for f, v in sorted(families.items())}
        values = list(means.values())
        result[name] = dict(
            families=means, mean=sum(values) / len(values) if values else None,
            ci95=interval(values, draws), worlds=len(each), worlds_mean=sum(each) / len(each) if each else None,
            worlds_ci95=interval(each, draws),
        )  # fmt: skip
    return result
