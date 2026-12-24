"""B↔E 파일 교환과 B 쪽 예측 보관함. 만료·역순·중복·부분 갱신을 한곳에서 판정한다."""

from collections import namedtuple
import json
import os
from pathlib import Path

from . import contract

Offer = namedtuple("Offer", "accepted reason zones")


class ForecastCache:
    """Newest valid result per show and zone of one run. Never measured data or fares."""

    def __init__(self, run_id):
        self.run_id = run_id
        self.seen = {}  # forecast_id -> canonical content
        self.rows = {}  # (show, zone) -> [(received_at, row)], oldest first
        self.log = []

    def _result(self, now, accepted, reason, zones=()):
        self.log.append(dict(at=now, accepted=accepted, reason=reason, zones=list(zones)))
        return Offer(accepted, reason, tuple(zones))

    def offer(self, rows, now):
        """The whole bundle is checked before a single zone changes."""
        if contract.problem_e_to_b(rows) is not None:
            return self._result(now, False, "INVALID")
        content = {r["forecast_id"]: contract.dumps(r) for r in rows}
        if any(self.seen.get(k, v) != v for k, v in content.items()):
            return self._result(now, False, "ID_CONFLICT")
        if any(r["as_of"] > now for r in rows):
            return self._result(now, False, "FUTURE")
        if all(k in self.seen for k in content):
            return self._result(now, False, "DUPLICATE")
        self.seen.update(content)
        if rows[0]["valid_until"] <= now:
            return self._result(now, False, "EXPIRED")
        zones = []
        for row in rows:
            kept = self.rows.setdefault((row["show_id"], row["zone_id"]), [])
            if any(old["as_of"] >= row["as_of"] for _, old in kept):
                continue
            kept.append((now, row))
            zones.append(row["zone_id"])
        return self._result(now, bool(zones), "ACCEPTED" if zones else "OLDER", zones)

    def get(self, show, zone, now):
        """The single newest result that had arrived and is still valid, else None."""
        for received, row in reversed(self.rows.get((show, zone), ())):
            if received <= now and row["as_of"] <= now < row["valid_until"]:
                return row
        return None


def publish(root, run_id, show_id, at, name, rows):
    """Write one finished file under <run>/<show>/<minute>/. An existing file stays."""
    check = dict(b_to_e=contract.problem_b_to_e, e_to_b=contract.problem_e_to_b)
    problem = check[name.partition(".")[0]](rows)
    if problem:
        raise ValueError(f"{name} 오류: {problem}")
    folder = Path(root) / run_id / show_id / at.replace("-", "").replace(":", "")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    temporary = folder / f".{name}.{os.getpid()}.tmp"
    temporary.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        os.link(temporary, path)  # atomic, and refuses to replace a published file
    finally:
        temporary.unlink()
    return path
