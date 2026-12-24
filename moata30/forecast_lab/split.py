"""가족 단위 분할과 누출 검사. 분별 행은 절대 나누지 않는다."""

from collections import Counter, defaultdict

KEYS = ("family_id", "demand_group_id", "pair_id")


def assign(families, ratio=(6, 2, 2)):
    """{family: split}, 6:2:2 in order inside each cell. Tiny cells keep train first."""
    cells, result = defaultdict(list), {}
    for f in families:
        cells[f["cell"]].append(f)
    for rows in cells.values():
        rows.sort(key=lambda f: (f["order"], f["family_id"]))
        n = len(rows)
        held = [max(1, round(n * r / sum(ratio))) if n >= 3 else 0 for r in ratio[1:]]
        train = n - sum(held)
        for k, f in enumerate(rows):
            result[f["family_id"]] = "train" if k < train else "validation" if k < train + held[0] else "test"
    return result


def leaks(rows):
    """Every family, demand origin or world that appears in more than one split."""
    found = []
    for key in KEYS:
        seen = defaultdict(set)
        for r in rows:
            seen[r[key]].add(r["split"])
        found += [dict(key=key, value=v, splits=sorted(s)) for v, s in sorted(seen.items()) if len(s) > 1]
    return found


def near_copies(groups, share=0.8):
    """groups: {demand_group: (split, calls)}. Same people and roads at nearly the same time."""

    def prints(calls):
        return Counter(
            (round(c["request_s"] / 60), c["headcount"], c["preferred_zone_id"], c["destination"]["edge"]) for c in calls
        )

    rows = [(name, s, prints(calls)) for name, (s, calls) in sorted(groups.items())]
    found = []
    for i, (a, s, x) in enumerate(rows):
        for b, z, y in rows[i + 1 :]:
            least = max(sum(x.values()), sum(y.values()))
            if s != z and least and sum((x & y).values()) / least >= share:
                found.append(dict(a=a, b=b, splits=[s, z]))
    return found


def weights(rows):
    """New-request targets of one demand origin count once, however often it was driven."""
    count = Counter((r["split"], r["demand_group_id"]) for r in rows)
    return {r["run_id"]: 1 / count[r["split"], r["demand_group_id"]] for r in rows}
