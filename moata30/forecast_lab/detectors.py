"""진입로 양단의 차량별 통과 원장. SUMO E1이 알려 준 앞부분 도달 시각만 쓴다."""

from .contract import known_at


class PassageBook:
    def __init__(self, entrances):
        self.entrances = entrances
        self.rows = []
        self.open = {}  # (entrance, vehicle) -> row
        self.last_exit = {}  # (entrance, vehicle) -> raw second, for repeated reports
        self.number = {}
        self.exit_only = {}

    def hit(self, entrance, side, vehicle, raw):
        """The front of a car reached one line. Repeats on other lanes are ignored."""
        key = entrance, vehicle
        now = self.open.get(key)
        if side == "in":
            if now is not None:
                return
            self.number[key] = self.number.get(key, 0) + 1
            row = dict(
                zone_id=self.entrances[entrance]["zone_id"],
                entrance_id=entrance,
                vehicle_id=vehicle,
                traversal_no=self.number[key],
                entered_raw_s=round(raw, 3),
                entered_s=known_at(raw),
                exited_raw_s=None,
                exited_s=None,
                closed_s=None,
                outcome="RIGHT_CENSORED",
            )
            self.rows.append(row)
            self.open[key] = row
        elif now is not None:
            self.last_exit[key] = raw
            self._close(key, known_at(raw), "COMPLETED")
            now.update(exited_raw_s=round(raw, 3), exited_s=known_at(raw))
        elif raw - self.last_exit.get(key, -1e9) > 5:
            # 구간 안에서 출발했거나 상류선을 놓친 차. 통과로 만들지 않고 수만 센다.
            self.last_exit[key] = raw
            self.exit_only[entrance] = self.exit_only.get(entrance, 0) + 1

    def _close(self, key, t, outcome):
        self.open.pop(key).update(closed_s=t, outcome=outcome)

    def seen(self, vehicle, edge, t):
        """An open car observed on a normal road outside the section took a side exit."""
        for key in [k for k in self.open if k[1] == vehicle]:
            if edge and not edge.startswith(":") and edge not in self.entrances[key[0]]["allowed_edges"]:
                self._close(key, t, "DIVERTED")

    def gone(self, vehicle, t, reason):
        for key in [k for k in self.open if k[1] == vehicle]:
            self._close(key, t, reason)

    def vehicles(self):
        return {vehicle for _, vehicle in self.open}

    def table(self, clock, **ids):
        """Rows with UTC seconds. outcome and closed_at are for scoring, not for input."""
        at = lambda s: None if s is None else clock.at(s)
        return [
            dict(
                ids,
                **{k: r[k] for k in ("zone_id", "entrance_id", "vehicle_id", "traversal_no")},
                entered_at=at(r["entered_s"]),
                exited_at=at(r["exited_s"]),
                closed_at=at(r["closed_s"]),
                outcome=r["outcome"],
                entered_raw_s=r["entered_raw_s"],
                exited_raw_s=r["exited_raw_s"],
            )
            for r in self.rows
        ]
