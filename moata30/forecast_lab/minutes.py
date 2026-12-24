"""원장 → 분 경계 행. 0초의 초기 상태는 행으로 만들지 않고 첫 분은 (0, 60]이다."""

from heapq import heappop, heappush

from .ledger import Accounts


class Feeder:
    """Accounts at each minute end, fed in the order of occurrence or of arrival.

    known=True shows only what had arrived by t. An entity's later events wait until its
    earlier ones are known. A late event never enters the flow of another minute.
    """

    def __init__(self, bays, known=False):
        zones = {}
        for name, zone in bays.items() if not isinstance(next(iter(bays.values())), tuple) else ():
            zones.setdefault(zone, []).append(name)
        self.accounts = Accounts(zones or bays)
        self.known = known
        self.waiting, self.latest = [], {}
        self.taken = 0

    def push(self, events):
        for e in events:
            at = e["sim_s"]
            if self.known:
                at = max(e["available_s"], self.latest.get(e["entity_id"], 0))
                self.latest[e["entity_id"]] = at
            heappush(self.waiting, (at, e["sequence"], e))
            self.taken += 1

    def boundary(self, t):
        """Call take_flows() on the accounts after reading them."""
        while self.waiting and self.waiting[0][0] <= t:
            event = heappop(self.waiting)[2]
            self.accounts.apply(event, counted=event["sim_s"] > t - 60)
        return self.accounts


def feed(events, bays, end_s, known=False):
    """Yield (t, accounts) at every minute end, after all events of second t."""
    feeder = Feeder(bays, known)
    feeder.push(events)
    for t in range(60, int(end_s) + 1, 60):
        yield t, feeder.boundary(t)
        feeder.accounts.take_flows()


def reported_gap(gaps, zone, t):
    """Was any part of the minute (t-60, t] lost before it reached the forecaster?"""
    return any(g["zone_id"] == zone and g["from_s"] < t and t - 60 < g["until_s"] for g in gaps)


def stamped(notices, clock):
    """Notices given in simulation seconds, with the announced end in UTC."""
    return [(k, end if isinstance(end, str) else clock.at(end), people) for k, end, people in notices]


def notice_at(notices, t):
    """The newest public schedule known at t: (scheduled_end_at, expected_attendance)."""
    known = [n for n in notices if n[0] <= t]
    if not known:
        raise ValueError(f"{t}초까지 공지된 종료 예정이 없습니다.")
    return known[-1][1:]


def row(accounts, zone, t, clock, meta):
    end, people = notice_at(stamped(meta["notices"], clock), t)
    return dict(
        scenario_id=meta["scenario_id"],
        run_id=meta["run_id"],
        show_id=meta["show_id"],
        zone_id=zone,
        bucket_at=clock.at(t),
        scheduled_end_at=end,
        expected_attendance=people,
        **accounts.snapshot(zone, t),
    )


def build(events, clock, bays, end_s, meta, known=False):
    return [
        row(accounts, zone, t, clock, meta)
        for t, accounts in feed(events, bays, end_s, known)
        for zone in bays
    ]


def balance_errors(events, clock, bays, end_s):
    """W(t)-W(t-60) = new - canceled - expired - boarded + in - out - other endings."""
    before, errors = dict.fromkeys(bays, 0), []
    for t, accounts in feed(events, bays, end_s):
        moved = [0, 0]
        for zone in bays:
            f = accounts.flow[zone]
            now = accounts.snapshot(zone, t)["waiting_people"]
            want = f["new"] + f["in"] - f["out"] - sum(
                f[k] for k in ("canceled", "expired", "boarded", "no_show", "ineligible", "lost")
            )
            if now - before[zone] != want:
                errors.append(dict(t=t, zone=zone, change=now - before[zone], explained=want))
            before[zone] = now
            moved[0] += f["in"]
            moved[1] += f["out"]
        if moved[0] != moved[1]:
            errors.append(dict(t=t, zone=None, moved_in=moved[0], moved_out=moved[1]))
    return errors
