"""Rising water: how fast the stream is coming up, and when it will reach the alarm level at that rate.

The JSN-SR04T looks straight down. level = mount_level - distance. The node already reports the median of 5
pings; the server adds three more defences against bad echoes (rain, a spider web, the 20 to 25 cm blind zone):

* readings inside the blind zone are dropped, but if the water was already within 35 cm of the sensor and
  then the echoes stop making sense, that itself is an ALERT ("water at the sensor");
* a reading more than 25 cm away from the median of the last three is held until the next one agrees;
* the level used is the median of the last three accepted readings.

The rate is the larger of a Theil-Sen slope (median of pairwise slopes, so one bad point cannot swing it) over
the last 30 minutes, and the plain slope of the smoothed level over the last 10 minutes, which catches the start
of a flash rise sooner. At that rate, eta = (alarm - level) / rate.

* ALERT: level at or over the alarm, or rising at least 6 cm/h with eta of 90 minutes or less, two reports
  in a row.
* WATCH: rising at least 6 cm/h with eta of 3 hours or less.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np

BLIND_MM = 250            # JSN-SR04T V3.0: maker says 20 cm, sellers 21 to 25 cm; take the worst
MAX_MM = 6000


@dataclass
class WaterParams:
    min_rate: float = 0.06       # m/h
    alert_eta_min: float = 90
    watch_eta_min: float = 180
    spike_m: float = 0.25
    near_sensor_m: float = 0.35
    slope_window_s: int = 1800
    fast_window_s: int = 600


@dataclass
class WaterState:
    level: int = 0
    level_m: float | None = None
    rate_mh: float | None = None
    eta_min: float | None = None
    reason: str = ""


def theil_sen(t, y) -> float:
    t, y = np.asarray(t, float), np.asarray(y, float)
    i, j = np.triu_indices(len(t), 1)
    dt = t[j] - t[i]
    ok = dt > 0
    return float(np.median((y[j] - y[i])[ok] / dt[ok])) if ok.any() else 0.0


class WaterDetector:
    def __init__(self, mount_level_m: float, alarm_level_m: float, p: WaterParams | None = None):
        self.mount, self.alarm, self.p = mount_level_m, alarm_level_m, p or WaterParams()
        self.raw = deque(maxlen=3)
        self.acc: deque = deque(maxlen=12)        # (t, smoothed level)
        self.pending = None
        self.fast = 0

    def update(self, t: int, dist_mm: int | None) -> WaterState:
        last = self.acc[-1][1] if self.acc else None
        if dist_mm is None or dist_mm < BLIND_MM or dist_mm > MAX_MM:
            if last is not None and self.mount - last <= self.p.near_sensor_m:
                return WaterState(2, last, None, 0.0, f"water was {100 * (self.mount - last):.0f} cm below the sensor "
                                                     "and the echo is now lost: water may be at the sensor")
            return WaterState(0, last)
        lv = self.mount - dist_mm / 1000.0
        if len(self.raw) == 3 and abs(lv - float(np.median(self.raw))) > self.p.spike_m:
            if self.pending is None or abs(lv - self.pending) > 0.1:
                self.pending = lv
                return WaterState(0, last)
        self.pending = None
        self.raw.append(lv)
        sm = float(np.median(self.raw))
        self.acc.append((t, sm))
        pts = [(tt, y) for tt, y in self.acc if t - tt <= self.p.slope_window_s]
        rate = theil_sen([x[0] for x in pts], [x[1] for x in pts]) * 3600 if len(pts) >= 4 else None
        recent = [(tt, y) for tt, y in self.acc if t - tt <= self.p.fast_window_s]
        if len(recent) >= 3 and recent[-1][0] > recent[0][0]:
            fast = (recent[-1][1] - recent[0][1]) / (recent[-1][0] - recent[0][0]) * 3600
            rate = fast if rate is None else max(rate, fast)
        st = WaterState(0, sm, rate)
        if rate is not None and rate > 0:
            st.eta_min = max(0.0, (self.alarm - sm) / rate * 60)
        rising = rate is not None and rate >= self.p.min_rate
        self.fast = self.fast + 1 if rising and st.eta_min is not None and st.eta_min <= self.p.alert_eta_min else 0
        if sm >= self.alarm and len(self.raw) >= 2 and sorted(self.raw)[-2] >= self.alarm:
            st.level, st.reason = 2, f"water {100 * (sm - self.alarm):.0f} cm over the alarm level"
        elif self.fast >= 2:
            st.level = 2
            st.reason = f"rising {100 * rate:.0f} cm/h, {100 * (self.alarm - sm):.0f} cm below the alarm level: reaches it in about {st.eta_min:.0f} min"
        elif rising and st.eta_min is not None and st.eta_min <= self.p.watch_eta_min:
            st.level = 1
            st.reason = f"rising {100 * rate:.0f} cm/h, alarm level in about {st.eta_min:.0f} min"
        return st
