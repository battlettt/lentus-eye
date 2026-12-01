"""Smoke: a PM2.5 rise at one node that its neighbours do not share.

Regional haze (smoke from fires hundreds of km away) lifts every node in the network together. A fire on
the watched hillside lifts one node, or a few. So each node's excess over its own baseline is compared with
the median excess of its neighbours, and the bar is raised when the neighbours themselves disagree, which is
what patchy haze looks like.

    base_i   = 20th percentile of node i's own last 24 h          (its normal air)
    excess_i = pm_i - base_i
    resid_i  = excess_i - median(excess_j, neighbours j)          (what the region does not explain)
    bar_i    = floor + k * spread(excess_j)                       (spread = 1.4826 x MAD)

A sample is a hit when resid_i > bar_i. Two of the last three hits is a WATCH; six of the last eight, or three
in a row that keep rising past three times the bar, is an ALERT. With fewer than two neighbours reporting, the
node falls back to its own excess with a higher bar.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np

from .data import haversine_km


@dataclass
class SmokeParams:
    radius_km: float = 60.0
    window: int = 288            # 24 h of 5-minute samples
    base_pct: float = 20.0
    floor: float = 12.0          # ug/m3
    k: float = 2.0
    alone_floor: float = 35.0
    min_history: int = 36        # 3 h before a node may alert at all


@dataclass
class SmokeState:
    level: int = 0               # 0 clear, 1 watch, 2 alert
    pm25: float | None = None
    resid: float = 0.0
    bar: float = 0.0
    neighbours: int = 0
    reason: str = ""


class SmokeDetector:
    def __init__(self, positions: dict, p: SmokeParams | None = None):
        self.p = p or SmokeParams()
        self.pos = dict(positions)
        self.hist = {n: deque(maxlen=self.p.window) for n in self.pos}
        self.hits = {n: deque(maxlen=8) for n in self.pos}
        self.resids = {n: deque(maxlen=3) for n in self.pos}
        self.nbrs = {n: [m for m in self.pos if m != n and haversine_km(*self.pos[n], *self.pos[m]) <= self.p.radius_km]
                     for n in self.pos}

    def _base(self, n):
        h = self.hist[n]
        return float(np.percentile(h, self.p.base_pct)) if len(h) >= self.p.min_history else None

    def update(self, readings: dict) -> dict:
        """readings: {node: PM2.5 in ug/m3, or None when the node did not report}. Call once per 5-minute slot."""
        base = {n: self._base(n) for n in self.pos}
        excess = {n: readings[n] - base[n] for n in self.pos
                  if readings.get(n) is not None and base[n] is not None}
        out = {}
        for n in self.pos:
            pm = readings.get(n)
            st = SmokeState(pm25=pm)
            if pm is not None and n in excess:
                e = [excess[m] for m in self.nbrs[n] if m in excess]
                st.neighbours = len(e)
                if len(e) >= 2:
                    med = float(np.median(e))
                    spread = 1.4826 * float(np.median(np.abs(np.array(e) - med)))
                    st.resid, st.bar = excess[n] - med, self.p.floor + self.p.k * spread
                else:
                    st.resid, st.bar = excess[n], self.p.alone_floor
                hit = st.resid > st.bar
                self.hits[n].append(hit)
                self.resids[n].append(st.resid)
                h, r = list(self.hits[n]), list(self.resids[n])
                if sum(h[-8:]) >= 6 or (len(r) == 3 and all(h[-3:]) and r[0] < r[1] < r[2] and r[2] > 3 * st.bar):
                    st.level = 2
                elif sum(h[-3:]) >= 2:
                    st.level = 1
                if st.level:
                    st.reason = (f"PM2.5 {pm:.0f} ug/m3; {sum(h)} of the last {len(h)} readings stood more than {st.bar:.0f} ug/m3 "
                                 f"above what its own baseline and {st.neighbours} neighbours explain (latest {st.resid:+.0f})")
            if pm is not None:
                self.hist[n].append(pm)
            out[n] = st
        return out
