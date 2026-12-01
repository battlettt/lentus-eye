"""Simulator. What is real and what is made up:

REAL  ambient PM2.5: NAPS hourly data at 11 Greater Toronto Area stations, May to September 2023, including the
      June 2023 wildfire smoke. Each simulated node sits at one station and breathes that station's air.
REAL  stream level: Water Survey of Canada 5-minute levels at 7 southern Ontario gauges, November 2026.
MADE  everything else: the SPS30's error, local smoke nuisances, the fire and its plume, the whole thermal scene
      (sun, cloud, grass, trees, rocks, reflections, the fire's radiance), the JSN-SR04T's noise and bad echoes.

Thermal pixels mix radiance, not temperature: a 1 m2 flame inside a 400 m2 pixel raises that pixel by about
5 K, not by hundreds. Radiance uses Planck's law at 10 um, the middle of the MLX90640's band.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from . import data

ROWS, COLS = 24, 32
SLOT = 300
IFOV_H, IFOV_V = math.radians(55 / 32), math.radians(35 / 24)     # MLX90640 55 x 35 degree version
C2, LAM = 14388.0, 10.0                                           # um K, um
LAT = 43.7


def planck(t_c):
    return 1.0 / np.expm1(C2 / (LAM * (np.asarray(t_c, float) + 273.15)))


def inv_planck(b):
    return C2 / (LAM * np.log1p(1.0 / np.asarray(b, float))) - 273.15


def sun(day_of_year: int, hour: float):
    """Solar elevation and azimuth (degrees, azimuth from north) at LAT, local solar time."""
    dec = math.radians(23.44) * math.sin(2 * math.pi * (284 + day_of_year) / 365)
    ha = math.radians(15 * (hour - 12))
    la = math.radians(LAT)
    se = math.sin(la) * math.sin(dec) + math.cos(la) * math.cos(dec) * math.cos(ha)
    el = math.asin(max(-1, min(1, se)))
    ca = (math.sin(dec) - math.sin(el) * math.sin(la)) / max(1e-9, math.cos(el) * math.cos(la))
    az = math.degrees(math.acos(max(-1, min(1, ca))))
    return math.degrees(el), (az if ha <= 0 else 360 - az)


# ------------------------------------------------------------------ weather --
@dataclass
class Weather:
    air: np.ndarray       # C, per 5-min slot
    cloud: np.ndarray     # 0 overcast .. 1 clear, per slot
    doy0: int


def weather(rng, n_days: int, doy0: int) -> Weather:
    n = n_days * 288
    tod = (np.arange(n) % 288) * SLOT / 3600
    mean = np.repeat(rng.uniform(13, 25, n_days), 288)
    amp = np.repeat(rng.uniform(3, 8, n_days), 288)
    air = mean + amp * np.sin(2 * np.pi * (tod - 9) / 24)
    regime = rng.choice([1.0, 0.6, 0.2], n_days, p=[0.5, 0.3, 0.2])
    hourly = np.clip(np.repeat(regime, 24) + rng.normal(0, 0.2, n_days * 24), 0.05, 1)
    cloud = np.interp(np.arange(n) / 12, np.arange(n_days * 24), hourly)
    return Weather(air, cloud, doy0)


# ------------------------------------------------------------------- scene --
class Scene:
    """One node's view across a valley at a hillside 250 to 900 m away."""

    def __init__(self, rng):
        self.rng = rng
        self.sky = int(rng.integers(0, 4))
        rows = np.arange(ROWS)
        frac = np.clip((rows - self.sky) / max(1, ROWS - 1 - self.sky), 0, 1)
        self.dist = 900 * (250 / 900) ** frac                                  # m, per row
        self.area = (self.dist * IFOV_H) * (self.dist * IFOV_V) / 0.5          # m2, slope seen at 30 degrees
        self.kind = np.zeros((ROWS, COLS), int)                                # 0 grass, 1 trees, 2 rock, 3 sky
        self.kind[: self.sky] = 3
        for _ in range(int(rng.integers(2, 6))):                               # tree stands
            r, c = rng.integers(self.sky, ROWS), rng.integers(0, COLS)
            rr, cc = np.ogrid[:ROWS, :COLS]
            self.kind[((rr - r) ** 2 / rng.uniform(4, 16) + (cc - c) ** 2 / rng.uniform(4, 30) < 1) & (self.kind == 0)] = 1
        for _ in range(int(rng.integers(3, 7))):                               # rock outcrops, 1 to 3 pixels
            r, c = rng.integers(self.sky, ROWS), rng.integers(0, COLS - 2)
            self.kind[r, c: c + int(rng.integers(1, 4))] = 2
        g = np.choose(self.kind, [rng.uniform(8, 14, (ROWS, COLS)), rng.uniform(2, 5, (ROWS, COLS)),
                                  rng.uniform(22, 34, (ROWS, COLS)), np.zeros((ROWS, COLS))])
        self.gain = g * rng.uniform(0.7, 1.1)                                  # slope aspect
        self.tau = np.choose(self.kind, [1800, 900, 7200, 600]).astype(float)
        self.offset = rng.normal(0, 0.6, (ROWS, COLS))
        # sun glint: a wet rock face or a metal roof reflecting the sun at one azimuth; sometimes the low sun
        # itself crosses the top row of the view.
        self.glints = []
        cand = np.argwhere(self.kind != 3)
        for _ in range(int(rng.integers(1, 3))):
            r, c = cand[rng.integers(len(cand))]
            self.glints.append((int(r), int(c), rng.uniform(100, 260), rng.uniform(25, 90), 4.0))
        if rng.random() < 0.5:
            self.glints.append((self.sky, int(rng.integers(0, COLS)), rng.uniform(280, 300), 300.0, 2.5))

    def frames(self, w: Weather, rng) -> np.ndarray:
        n = len(w.air)
        out = np.empty((n, ROWS, COLS), np.float32)
        T = w.air[0] + self.offset.copy()
        for i in range(n):
            doy, hour = w.doy0 + i // 288, (i % 288) * SLOT / 3600
            el, az = sun(doy, hour)
            s = max(0.0, math.sin(math.radians(el))) * w.cloud[i]
            night = (el < 0) * (1 - 0.8 * (1 - w.cloud[i])) * 3.0               # clear nights cool open ground
            drive = w.air[i] + self.gain * s + self.offset - night * (self.kind == 0)
            T += (drive - T) * (1 - np.exp(-SLOT / self.tau))
            f = T.copy()
            f[self.kind == 3] = w.air[i] - 8 - 20 * w.cloud[i]
            for r, c, gaz, amp, width in self.glints:
                daz = (az - gaz + 180) % 360 - 180
                if el > 2 and w.cloud[i] > 0.5 and abs(daz) < 3 * width:
                    f[r, c] = inv_planck(planck(f[r, c]) + (planck(f[r, c] + amp) - planck(f[r, c])) * math.exp(-0.5 * (daz / width) ** 2))
            out[i] = f
        out += rng.normal(0, 0.25, out.shape).astype(np.float32) + rng.normal(0, 0.2, (n, 1, 1)).astype(np.float32)
        return out


# -------------------------------------------------------------------- fire --
@dataclass
class Fire:
    start: int            # slot index of ignition
    row: int
    col: int
    u: float              # position inside the pixel, 0..1
    v: float
    speed: float          # m/min, spread of the edge
    toward: np.ndarray    # per slot, 1 when the wind carries smoke to the node's sensor

    def radius(self, i: int) -> float:
        return 0.0 if i < self.start else 0.3 + self.speed * (i - self.start) * SLOT / 60

    def areas(self, i: int):
        r = self.radius(i)
        flame = math.pi * (r * r - max(0.0, r - 0.5) ** 2)
        return flame, math.pi * max(0.0, r - 0.5) ** 2


def make_fire(rng, scene: Scene, start: int, n: int) -> Fire:
    ok = np.argwhere(scene.kind[scene.sky + 1:] < 2) + [scene.sky + 1, 0]
    r, c = ok[rng.integers(len(ok))]
    p_toward = rng.uniform(0.3, 0.8)
    hours = (rng.random(n // 12 + 2) < p_toward).astype(float)
    return Fire(start, int(r), int(c), rng.random(), rng.random(), float(np.exp(rng.uniform(np.log(0.05), np.log(0.6)))),
                np.repeat(hours, 12)[:n])


def burn(frames: np.ndarray, scene: Scene, fire: Fire) -> None:
    """Adds the fire's radiance to frames in place: flame 900 C over half its front area, burnt ground +40 K."""
    g = 24
    ys, xs = (np.arange(g) + 0.5) / g, (np.arange(g) + 0.5) / g
    for i in range(fire.start, len(frames)):
        r = fire.radius(i)
        wx = scene.dist[fire.row] * IFOV_H
        wy = scene.area[fire.row] / wx
        reach = int(math.ceil(r / min(wx, wy))) + 1
        for dr in range(-reach, reach + 1):
            for dc in range(-reach, reach + 1):
                rr, cc = fire.row + dr, fire.col + dc
                if not (0 <= rr < ROWS and 0 <= cc < COLS) or scene.kind[rr, cc] == 3:
                    continue
                X = ((dc + xs[None, :] - fire.u) * wx)
                Y = ((dr + ys[:, None] - fire.v) * wy)
                d = np.hypot(X, Y)
                f_flame = float(((d <= r) & (d > r - 0.5)).mean()) * 0.5
                f_burnt = float((d <= r - 0.5).mean())
                if f_flame + f_burnt == 0:
                    continue
                t = frames[i, rr, cc]
                b = (1 - f_flame - f_burnt) * planck(t) + f_flame * planck(900) + f_burnt * planck(t + 40)
                frames[i, rr, cc] = min(300.0, float(inv_planck(b)))


def plume(fire: Fire, scene: Scene, n: int, rng) -> np.ndarray:
    """Extra PM2.5 at the node from its own fire, ug/m3. An assumed, simple near-field model:
    15 ug/m3 per (m2 of burning area)^0.7 at 500 m, falling with distance^1.5, only when the wind blows it over."""
    out = np.zeros(n)
    d = scene.dist[fire.row]
    for i in range(fire.start, n):
        fl, bu = fire.areas(i)
        out[i] = 15 * (fl + 0.2 * bu) ** 0.7 * (500 / d) ** 1.5 * fire.toward[i] * rng.lognormal(0, 0.5)
    return out


# --------------------------------------------------------------- particles --
def ambient_pm(day0: int, n_days: int, rng):
    """Real NAPS PM2.5 at each station, 5-minute steps, for days day0.. (day 0 = 1 May 2023)."""
    st, _, a = data.naps()
    n = n_days * 288
    t_hours = day0 * 24 + np.arange(n) * SLOT / 3600          # hours since 1 May 00:00
    out = np.full((len(st), n), np.nan)
    for k in range(len(st)):
        y = a[k]
        idx = np.arange(len(y)) + 0.5                              # hour-ending value centred mid-hour
        ok = np.isfinite(y)
        v = np.interp(t_hours, idx[ok], y[ok])
        gap = np.interp(t_hours, idx, (~ok).astype(float)) > 0.99
        out[k] = np.where(gap, np.nan, v)
    ar = np.zeros_like(out)
    e = rng.normal(0, 0.05, out.shape)
    for i in range(1, n):
        ar[:, i] = 0.8 * ar[:, i - 1] + e[:, i]
    return list(st), out * np.exp(ar)


def sps30(true_pm: np.ndarray, rng) -> np.ndarray:
    """Per-node gain and offset (the datasheet allows +-10 ug/m3 between units below 100), plus sample noise."""
    gain = rng.normal(1, 0.05, (true_pm.shape[0], 1))
    off = rng.normal(0, 1.0, (true_pm.shape[0], 1))
    m = gain * true_pm + off + rng.normal(0, 1, true_pm.shape) * (1 + 0.03 * np.nan_to_num(true_pm))
    return np.maximum(m, 0)


def nuisances(rng, n_nodes: int, n: int, rate_per_day=0.15) -> np.ndarray:
    """Short local smoke or dust that is not a wildfire: a vehicle on a dirt road, a campfire. Assumed:
    0.15 a day per node, 15 to 60 minutes, 15 to 80 ug/m3."""
    out = np.zeros((n_nodes, n))
    for k in range(n_nodes):
        for _ in range(rng.poisson(rate_per_day * n / 288)):
            s, L = int(rng.integers(0, n)), int(rng.integers(3, 13))
            out[k, s: s + L] += rng.uniform(15, 80) * rng.lognormal(0, 0.3, len(out[k, s: s + L]))
    return out


# ------------------------------------------------------------------- water --
def jsn_distances(level: np.ndarray, mount: float, rng, bad=0.003, lost=0.003) -> list:
    """What the node reports (median of 5 pings, mm): 3 mm noise, and rarely a bogus near echo or none at all."""
    d = (mount - level) * 1000 + rng.normal(0, 3, len(level))
    out = []
    for x in d:
        u = rng.random()
        if u < lost or x < 250:
            out.append(None if u < lost else int(rng.uniform(0, 250)))
        elif u < lost + bad:
            out.append(int(rng.uniform(250, 600)))
        else:
            out.append(int(round(x)))
    return out
