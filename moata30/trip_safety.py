"""Keep taxis with a passenger out of merges that currently let nobody in.

A turn that must yield has no capacity while the road it joins is a standing queue. In
the baseline run single taxis waited there until SUMO moved them after 300 s, and the
next one took their place. The planned trees cannot know such queues, so a moving taxi
checks the merges ahead against observed speeds and takes another legal route in time.

Only observed roads count as jammed. Nothing here moves, removes or hurries a car.
The seconds below are modelling assumptions that choose between routes. They are never
added to an ETA.
"""

import math

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra

CHANGE_M = 35  # road used by one lane change, about 2.5 s at 50 km/h
AHEAD_M = 2000  # queues further away may be gone on arrival
BLOCKED_S = 600  # merging into a standing queue
GAIN_S = 60  # a detour must be clearly better, or taxis would swing between routes
TRIES = 4


def follow_lanes(pairs, lengths, lanes):
    """How many roads can be driven without an impossible lane change.

    pairs: per turn, its (from lane, to lane) pairs, or None if the turn is not usable.
    lengths: usable metres of the road before each turn. lanes: {start lane: spare m}.
    """
    n = 0
    for n, (turn, length) in enumerate(zip(pairs, lengths), 1):
        after = {}
        for lane, spare in lanes.items():
            for f, t in turn or ():
                room = spare + length - abs(f - lane) * CHANGE_M
                if room >= 0:
                    # Pieces of a road shorter than one change add up.
                    keep = room if length < CHANGE_M else 0.0
                    after[t] = max(after.get(t, 0.0), min(keep, CHANGE_M))
        if not after:
            return n
        lanes = after
    return n + 1


class Links:
    """Compact turn graph that stays in memory beside SUMO, in RoutePlan indices.

    Per turn: cost (free-flow s), wait (expected s), avoid (route choice only, not time)
    and minor (must yield without a signal). ``turn_*`` list the allowed lane pairs.
    """

    ARRAYS = ("start", "to", "cost", "wait", "avoid", "minor", "turn_key", "turn_from", "turn_to")
    PREFIX = "link_"

    def __init__(self, **arrays):
        for name in self.ARRAYS:
            setattr(self, name, arrays[name])
        self.size = len(self.start) - 1

    def arrays(self):
        return {self.PREFIX + name: getattr(self, name) for name in self.ARRAYS}

    @classmethod
    def read(cls, data):
        """From an open npz file, or None for runs prepared without turn data."""
        if cls.PREFIX + "start" not in data:
            return None
        return cls(**{name: data[cls.PREFIX + name] for name in cls.ARRAYS})

    def arc(self, i, j):
        lo, hi = int(self.start[i]), int(self.start[i + 1])
        k = lo + int(np.searchsorted(self.to[lo:hi], j))
        return k if k < hi and self.to[k] == j else None

    def expected_wait(self, i, j):
        k = self.arc(i, j)
        return 0.0 if k is None else float(self.wait[k])

    def pairs(self, i, j):
        key = i * self.size + j
        lo, hi = np.searchsorted(self.turn_key, (key, key + 1))
        return tuple(zip(self.turn_from[lo:hi].tolist(), self.turn_to[lo:hi].tolist()))


class Detours:
    def __init__(self, plan, traffic):
        self.plan = plan
        self.traffic = traffic
        self.links = links = plan.links
        if links is None:
            return
        self.base = np.asarray(links.cost, "f8") + links.avoid
        self.wait = np.asarray(links.wait, "f8")
        minor = np.flatnonzero(links.minor)
        self.yielding = minor[np.argsort(links.to[minor], kind="stable")]
        self.joined = links.to[self.yielding]

    def blocked(self, i, j):
        k = self.links.arc(i, j)
        return k is not None and bool(self.links.minor[k]) and self.traffic.jammed(j)

    def blocked_ahead(self, path, pos=0.0, limit=AHEAD_M):
        """Merges into a standing queue on the next ``limit`` metres of this route."""
        if self.links is None:
            return 0
        count, metres = 0, -pos
        for i, j in zip(path, path[1:]):
            metres += float(self.plan.length[i])
            if metres > limit:
                break
            count += self.blocked(i, j)
        return count

    def weights(self):
        """Seconds per turn for choosing a route now."""
        start = self.links.start
        data = self.base + self.wait
        for i in self.traffic.mean:
            delay = self.traffic.delay(i)
            if delay > 0:
                # Observed delay already contains the wait, so take the larger.
                part = slice(start[i], start[i + 1])
                data[part] = self.base[part] + np.maximum(self.wait[part], delay)
            if self.traffic.jammed(i):
                lo, hi = np.searchsorted(self.joined, (i, i + 1))
                data[self.yielding[lo:hi]] += BLOCKED_S
        return data

    def better(self, path, lanes, room):
        """Another drivable route with fewer blocked merges and less delay, or None.

        The car is on path[0] in one of ``lanes`` with ``room`` metres left to change.
        """
        links, target = self.links, path[-1]
        arcs = [links.arc(i, j) for i, j in zip(path, path[1:])]
        if not arcs or None in arcs:
            return None
        data = self.weights()
        limit = float(data[arcs].sum()) - GAIN_S
        blocked = self.blocked_ahead(path, limit=math.inf)
        if limit <= 0 or not blocked:
            return None
        for _ in range(TRIES):
            matrix = csr_matrix((data, links.to, links.start), shape=(links.size, links.size))
            cost, before = dijkstra(
                matrix, indices=path[0], return_predecessors=True, limit=limit
            )
            if not math.isfinite(cost[target]):
                return None
            new = [target]
            while new[-1] != path[0]:
                new.append(int(before[new[-1]]))
            new.reverse()
            if self.blocked_ahead(new, limit=math.inf) >= blocked:
                return None
            lengths = [room, *(float(self.plan.length[i]) for i in new[1:-1])]
            n = follow_lanes(
                (links.pairs(i, j) for i, j in zip(new, new[1:])), lengths, dict(lanes)
            )
            if n == len(new):
                return new
            data[links.arc(new[n - 1], new[n])] += BLOCKED_S
        return None

    def from_here(self, path, lane, pos, speed):
        """(route or None, tried). A car close to its next turn keeps that turn."""
        need = max(25.0, 4 * speed)
        left = float(self.plan.length[path[0]]) - pos
        if left > need:
            new = self.better(path, {lane: 0.0}, left - need)
            if new:
                return new, True
        if len(path) < 3 or left + float(self.plan.length[path[1]]) <= need:
            return None, left > need
        lanes = {t: 0.0 for _, t in self.links.pairs(path[0], path[1])}
        room = float(self.plan.length[path[1]]) - max(0.0, need - left)
        new = self.better(path[1:], lanes, room) if lanes else None
        return (new and [path[0], *new]), True
