"""Keep cars from changing lanes onto an occupied sibling path inside a fork.

Several paths can start on one approach lane and stay closer than a car's width
for most of the junction. SUMO keeps cars apart that enter from that lane. A car
that changes lanes inside the junction is only checked against its new path, not
against the sibling beside it. In the map version 4 run such cars ended up next
to a standing queue, or cut in directly ahead of a moving car:

- 596500205: cars at rest on 1_0 and 1_1 at the same position (22 collisions).
- 436830738: from 1_1 to 1_0 at 12 m/s beside the exit queue on 0_0, with an
  emergency braking one second after each collision.
- 732440366: 025914 went from 1_2 to 1_1 beside 018809, standing on 0_0.

Only the changes that can end this way are closed, like the solid line before a
gore. Turns, lanes, speeds and right of way stay. Drivers change on the ordinary
road before or after the fork, where SUMO checks all neighbours. The closed
changes are a model value. No survey of the actual lane markings was available.
"""

from collections import defaultdict
import re
from xml.etree import ElementTree as ET

from .live_junctions import CHANGE_M, KEYS, Roads, _fork_gap, _key, _overlaps, _path, _signalled

SIDES = ("changeLeft", "changeRight")
CLOSED = "authority"  # The class netconvert itself writes for a closed lane change.


def _order(link):
    """Position of a path in the junction, counted from the right."""
    found = re.search(r"_(\d+)_(\d+)$", link.get("via") or "")
    return int(found[1]) + int(found[2]) if found else None


def _closed(link, side):
    allowed = (link.get(side) or "all").split()
    return not {"all", "passenger"} & set(allowed)


def unsafe_changes(links):
    """Changes (turn, side, neighbour) that can end beside a car on a third path."""

    def meets(other, here, there):
        if not _overlaps([other, there]):
            return False
        # A driver already follows cars on a sibling. Moving further away is safe.
        followed = other.get("fromLane") == here.get("fromLane")
        away = (_order(here) - _order(other)) * (_order(there) - _order(here)) > 0
        return not (followed and away)

    lanes = defaultdict(list)
    for c in links:
        lanes[c.get("to")].append(c)
    rows = []
    for group in lanes.values():
        group.sort(key=_order)
        for right, left in zip(group, group[1:]):
            for here, side, there in ((right, SIDES[0], left), (left, SIDES[1], right)):
                others = (c for c in links if c is not here and c is not there)
                if any(meets(c, here, there) for c in others):
                    rows.append((here, side, there))
    return rows


def _turns(roads, node):
    return [c for c in roads.at[node] if c.get("dir") != "t"]


def plan(root, actions):
    """Add closed changes to actions, after all other turn edits. Return the plan."""
    roads = Roads(root)
    existing = {_key(c) for c in roads.links}
    gone = {_key(a) for a in actions if a.tag == "delete"}
    edits = {_key(a): a for a in actions if a.tag == "connection"}
    added = {a.get("from") for k, a in edits.items() if k not in existing}
    rows = {}
    for node in sorted(k for k in roads.at if k in roads.junctions):
        incoming = roads.into[node]
        if _signalled(roads.junctions[node]) or not roads.complete(node):
            continue
        if len(incoming) != 1 or not incoming <= roads.driven:
            continue
        links = [c for c in _turns(roads, node) if _key(c) not in gone]
        sources = [c.get("fromLane") for c in links]
        if len({c.get("to") for c in links}) < 2 and len(set(sources)) == len(sources):
            continue
        source = next(iter(incoming))
        row = dict(
            length_m=round(_fork_gap(roads, node), 1),
            turns=sorted(map(_key, links)),
            close=[],
            open=[],
            reason=None,
        )
        if not all(roads.ends(c) and _path(c) and _order(c) is not None for c in links):
            row["reason"] = "교차로 내부 선형을 확인하지 못함"
            rows[node] = row
            continue
        changes = unsafe_changes(links)
        if not changes:
            continue
        if source in added:
            row["reason"] = "같은 접근로에 다른 연결 보정이 있음"
            row["open"] = [(_key(c), side) for c, side, _ in changes]
            rows[node] = row
            continue
        for here, side, there in changes:
            # Drivers from one lane choose their path on entry and need no road for it.
            room = max(roads.length(source), roads.length(here.get("to"))) >= CHANGE_M
            possible = room or here.get("fromLane") == there.get("fromLane")
            row["close" if possible else "open"].append((_key(here), side))
        if row["open"]:
            row["reason"] = "앞뒤 도로가 짧아 분기 밖에서 차로를 바꿀 수 없음"
        for key, side in row["close"]:
            if key not in edits:
                edits[key] = ET.SubElement(actions, "connection", dict(zip(KEYS, key)))
            edits[key].set(side, CLOSED)
        rows[node] = row
    return rows


def confirm(root, planned):
    """Return (closed, held) as found in the network netconvert actually wrote."""
    roads = Roads(root)
    closed, held = [], []
    for node, row in planned.items():
        base = dict(junction=node, length_m=row["length_m"])
        if row["reason"]:
            held.append(dict(base, open_changes=len(row["open"]), reason=row["reason"]))
        if not row["close"]:
            continue
        own = {_key(c): c for c in _turns(roads, node)}
        done = sorted(own) == row["turns"]
        done = done and all(_path(c) and _order(c) is not None for c in own.values())
        done = done and all(_closed(own[key], side) for key, side in row["close"])
        # Paths may have moved, so judge the final ones again.
        left = None
        if own and all(_path(c) and _order(c) is not None for c in own.values()):
            found = {(_key(c), side) for c, side, _ in unsafe_changes(list(own.values()))}
            left = sum(not _closed(own[key], side) for key, side in found - set(row["open"]))
        closed.append(
            dict(
                base,
                changes=[[*key, side] for key, side in row["close"]],
                open_before=len(row["close"]),
                open_after=left,
                applied=done and left == 0,
            )
        )
    return closed, held
