"""Turns detector states into alerts a person can act on, each with its reason.

FIRE when the heat detector alerts, or the smoke detector alerts, or both are at WATCH within 30 minutes of
each other (two weak signs that agree are stronger than either). FLOOD when the water detector alerts.
An alert is sent once and then held quiet for 2 hours unless it escalates from one sign to two.
"""
from __future__ import annotations

from dataclasses import dataclass, field

HOLD_S = 7200
PAIR_S = 1800


@dataclass
class Alert:
    node: int
    t: int
    kind: str           # "fire" or "flood"
    basis: str          # "heat", "smoke", "heat+smoke", "water"
    reason: str


@dataclass
class NodeFusion:
    node: int
    last_watch: dict = field(default_factory=lambda: {"heat": None, "smoke": None})
    last_sent: dict = field(default_factory=dict)

    def update(self, t, heat=None, smoke=None, water=None) -> list[Alert]:
        out = []
        for name, st in (("heat", heat), ("smoke", smoke)):
            if st is not None and st.level >= 1:
                self.last_watch[name] = (t, st)
        h, s = self.last_watch["heat"], self.last_watch["smoke"]
        fresh = lambda w: w is not None and t - w[0] <= PAIR_S  # noqa: E731
        fire = None
        if fresh(h) and fresh(s):
            fire = ("heat+smoke", f"heat: {h[1].reason}; smoke: {s[1].reason}")
        elif heat is not None and heat.level == 2:
            fire = ("heat", f"heat: {heat.reason}")
        elif smoke is not None and smoke.level == 2:
            fire = ("smoke", f"smoke: {smoke.reason}")
        if fire:
            out += self._send(t, "fire", *fire)
        if water is not None and water.level == 2:
            out += self._send(t, "flood", "water", f"water: {water.reason}")
        return out

    def _send(self, t, kind, basis, reason):
        prev = self.last_sent.get(kind)
        if prev and t - prev[0] < HOLD_S and not (basis == "heat+smoke" and prev[1] != basis):
            return []
        self.last_sent[kind] = (t, basis)
        return [Alert(self.node, t, kind, basis, reason)]
