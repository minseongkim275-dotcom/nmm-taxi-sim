"""Preserve each C+ stand corridor while varying the taxi trip at its ends."""

from heapq import heappop, heappush
from itertools import product, zip_longest
from random import Random

from .coverage import road_class

MIN_M, MAX_M = 350, 1500
LIMIT = 16


def _shared_turn(link):
    # The adjacency lookup already checks taxi permission on both lanes and the turn.
    return (
        link.getDirection() not in ("t", "T")
        and link.allows("passenger")
        and link.getFromLane().allows("passenger")
        and link.getToLane().allows("passenger")
    )


def _legs(route, before, blocked, rng):
    """Find short legal paths directed into or out of the existing corridor."""
    anchor = route[0] if before else route[-1]
    core = frozenset([route[0].getFromNode()] + [e.getToNode() for e in route])
    pending = [(0, anchor.getID(), (), frozenset())]
    visited = set()
    endpoints = []
    while pending:
        distance, key, path, nodes = heappop(pending)
        if key in visited:
            continue
        visited.add(key)
        edge = path[-1] if path else anchor
        links = edge.getAllowedIncoming("taxi") if before else edge.getAllowedOutgoing("taxi")
        kind = edge.getType().partition("|")[0].removeprefix("highway.")
        if (
            distance >= MIN_M
            and edge.getLength() >= 12
            and kind not in ("motorway", "trunk")
            and not kind.endswith("_link")
        ):
            # Prefer neighborhood roads and network boundaries over mid-arterial starts.
            penalty = 150 if links and road_class(edge) == "arterial" else 0
            endpoints.append((penalty, distance, path[::-1] if before else path, nodes))
        for other, turns in links.items():
            target = other.getFromNode() if before else other.getToNode()
            length = distance + other.getLength()
            if (
                other.getID() in blocked
                or other.getID() in visited
                or other.getFunction()
                or length > MAX_M
                or target in core
                or target in nodes
                or not any(_shared_turn(turn) for turn in turns)
            ):
                continue
            heappush(pending, (length, other.getID(), path + (other,), nodes | {target}))

    # Use a fresh length target per choice and randomize ties among similar roads.
    choices = []
    while endpoints and len(choices) < LIMIT - 1:
        target_m = rng.uniform(MIN_M, MAX_M)
        best = min(endpoints, key=lambda e: e[0] + abs(e[1] - target_m) + rng.uniform(0, 100))
        choices.append(best[1:])
        endpoints.remove(best)
    return choices


def variants(route, side, seed, blocked_ids):
    """Return the original tuple first, then up to 15 routes with 350–1500 extra metres."""
    route = tuple(route)
    rng = Random(f"jamsil-taxi-{side}-{seed}")
    blocked = set(blocked_ids) | {edge.getID() for edge in route}
    inbound = _legs(route, True, blocked, rng)
    outbound = _legs(route, False, blocked, rng)
    pairs = [
        a + route + b
        for (da, a, na), (db, b, nb) in product(inbound, outbound)
        if da + db <= MAX_M and na.isdisjoint(nb)
    ]
    rng.shuffle(pairs)
    starts = [path + route for _, path, _ in inbound]
    ends = [route + path for _, path, _ in outbound]
    result = [route]
    for batch in zip_longest(starts, ends, pairs):
        for candidate in batch:
            if candidate:
                result.append(candidate)
                if len(result) == LIMIT:
                    return result
    return result
