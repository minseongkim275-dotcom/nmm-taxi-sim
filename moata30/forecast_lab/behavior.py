"""승객과 기사의 잠재 성향. 누가 먼저 물었는지와 무관하게 같은 답을 준다."""

import hashlib


class Fate:
    """Uniform numbers keyed by pair, entity, decision and how often it was asked."""

    def __init__(self, pair_id):
        self.pair_id = pair_id

    def draw(self, entity, decision, index):
        key = f"{self.pair_id}|{entity}|{decision}|{index}".encode()
        return int.from_bytes(hashlib.sha256(key).digest()[:8], "big") / 2**64

    def yes(self, probability, entity, decision, index):
        return self.draw(entity, decision, index) < probability

    def seconds(self, low, high, entity, decision, index):
        return low + int(self.draw(entity, decision + ":s", index) * (high - low + 1))


def cancel_probability(c, waited_s, assigned):
    """One minute of 1-exp(-rate). The rate grows with the time already waited."""
    from math import exp

    rate = c["cancel_per_min_assigned"] if assigned else c["cancel_per_min_waiting"]
    return 1 - exp(-rate * (1 + c["cancel_growth"] * waited_s / 600))
