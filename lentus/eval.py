"""Benchmark: Lentus Eye against the naive rules, on real air and water data with simulated fires.

Fire: each scenario is 6 days of real NAPS PM2.5 at 11 GTA stations, one simulated node per station. Four
of the nodes also get a simulated thermal camera. Days 1 to 4 let the detectors learn; days 5 and 6 are
scored. One of the four camera nodes has a fire start at a random time in the first 30 hours of day 5.
Windows starting 1 May to 10 June are the DEV set the thresholds were tuned on; windows starting 16 June to
24 September are the TEST set, untouched while tuning. Both include wildfire haze days.

Water: the real 5-minute levels of 7 Water Survey of Canada gauges, November 2026, read through a simulated
JSN-SR04T 1.6 m above each stream's dry-weather level, 10 noise seeds per gauge. The alarm level is set at
0.30 m or 0.50 m above dry weather. These are chosen alarm levels, not official flood levels.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np

from . import data, sim
from .fuse import NodeFusion
from .heat import HeatDetector
from .lora import quantize
from .smoke import SmokeDetector
from .water import WaterDetector

DAYS, LEARN = 6, 4
NAIVE_PM, NAIVE_HOT = 35.0, 60.0
DETECT_WINDOW = 6 * 3600
HOLD = 7200


def episodes(times, hold=HOLD):
    """Alert rising edges, merging alerts closer than `hold` seconds."""
    out, last = [], None
    for t in times:
        if last is None or t - last >= hold:
            out.append(t)
        last = t
    return out


@dataclass
class FireScore:
    lead: dict = field(default_factory=lambda: {k: [] for k in METHODS})
    radius: dict = field(default_factory=lambda: {k: [] for k in METHODS})
    missed: dict = field(default_factory=lambda: {k: 0 for k in METHODS})
    fa: dict = field(default_factory=lambda: {k: [0, 0.0, 0, 0.0] for k in METHODS})   # clear: n, node-days; haze: n, node-days
    fires: int = 0


METHODS = ["smoke_naive", "smoke", "heat_naive", "heat", "fused"]


def haze_days(day0):
    _, _, a = data.naps()
    out = set()
    for d in range(DAYS):
        h = a[:, (day0 + d) * 24:(day0 + d + 1) * 24]
        if np.isfinite(h).any() and np.nanmedian(np.nanmean(h, axis=1)) > 25:
            out.add(d)
    return out


def fire_scenario(seed: int, day0: int, sc: FireScore):
    rng = np.random.default_rng(seed)
    n = DAYS * 288
    ids, amb = sim.ambient_pm(day0, DAYS, rng)
    st = data.naps()[0]
    pm = amb + sim.nuisances(rng, len(ids), n)
    cams = list(rng.choice(len(ids), 4, replace=False))
    fire_node = cams[0]
    start = LEARN * 288 + int(rng.integers(0, 30 * 12))
    w = sim.weather(rng, DAYS, 121 + day0)
    scenes, frames = {}, {}
    for k in cams:
        scenes[k] = sim.Scene(rng)
        frames[k] = scenes[k].frames(w, rng)
    fire = sim.make_fire(rng, scenes[fire_node], start, n)
    sim.burn(frames[fire_node], scenes[fire_node], fire)
    pm[fire_node] += sim.plume(fire, scenes[fire_node], n, rng)
    meas = sim.sps30(pm, rng)

    smoke = SmokeDetector({k: st[i][1:] for k, i in enumerate(ids)})
    heats = {k: HeatDetector() for k in cams}
    fus = {k: NodeFusion(k) for k in cams}
    alerts = {m: {k: [] for k in range(len(ids))} for m in METHODS}
    for i in range(n):
        t = (day0 + i // 288) * 86400 + (i % 288) * 300
        rd = {k: (None if np.isnan(meas[k, i]) else float(meas[k, i])) for k in range(len(ids))}
        ss = smoke.update(rd)
        for k in range(len(ids)):
            if rd[k] is not None and rd[k] > NAIVE_PM:
                alerts["smoke_naive"][k].append(t)
            if ss[k].level == 2:
                alerts["smoke"][k].append(t)
        for k in cams:
            fr = quantize(frames[k][i])
            hs = heats[k].update(t, fr)
            if float(frames[k][i].max()) > NAIVE_HOT:        # the node reports the exact hottest pixel
                alerts["heat_naive"][k].append(t)
            if hs.level == 2:
                alerts["heat"][k].append(t)
            if fus[k].update(t, heat=hs, smoke=ss[k]):
                alerts["fused"][k].append(t)
    t_ign = day0 * 86400 + start * 300
    t_eval = (day0 + LEARN) * 86400
    hz = haze_days(day0)
    sc.fires += 1
    for m in METHODS:
        nodes = cams if m in ("heat_naive", "heat", "fused") else range(len(ids))
        for k in nodes:
            eps = [t for t in episodes(alerts[m][k]) if t >= t_eval]
            for t in eps:
                if k == fire_node and t >= t_ign:
                    continue
                d = (t // 86400) - day0
                sc.fa[m][2 if d in hz else 0] += 1
            for d in range(LEARN, DAYS):
                lo, hi = (day0 + d) * 86400, (day0 + d + 1) * 86400
                if k == fire_node:
                    hi = min(hi, t_ign)
                span = max(0, hi - lo) / 86400
                sc.fa[m][3 if d in hz else 1] += span
        hits = [t for t in alerts[m][fire_node] if t_ign <= t <= t_ign + DETECT_WINDOW]
        if hits:
            sc.lead[m].append((hits[0] - t_ign) / 60)
            sc.radius[m].append(fire.radius((hits[0] - day0 * 86400) // 300))
        else:
            sc.missed[m] += 1


def _one(args):
    sc = FireScore()
    fire_scenario(*args, sc)
    return sc


def run_fire(starts, seed0, workers: int = 1):
    jobs = [(seed0 + j, d0) for j, d0 in enumerate(starts)]
    if workers > 1:
        from multiprocessing import Pool
        with Pool(workers) as pool:
            parts = pool.map(_one, jobs)
    else:
        parts = [_one(j) for j in jobs]
    sc = FireScore()
    for p in parts:
        sc.fires += p.fires
        for m in METHODS:
            sc.lead[m] += p.lead[m]
            sc.radius[m] += p.radius[m]
            sc.missed[m] += p.missed[m]
            sc.fa[m] = [a + b for a, b in zip(sc.fa[m], p.fa[m])]
    return sc


@dataclass
class WaterScore:
    events: int = 0
    lead: dict = field(default_factory=dict)
    missed: dict = field(default_factory=dict)
    late: dict = field(default_factory=dict)
    fa: dict = field(default_factory=dict)
    months: float = 0.0


def _runs(times, gap=1800):
    """Group alert times into runs; returns [(start, end)]."""
    out = []
    for t in times:
        if out and t - out[-1][1] <= gap:
            out[-1][1] = t
        else:
            out.append([t, t])
    return out


def crossings(t, lv, alarm, rearm=0.05, sep=6 * 3600):
    """Times the true level first reaches the alarm, after being at least `rearm` below it, `sep` apart."""
    out, armed = [], True
    for ti, x in zip(t, lv):
        if armed and x >= alarm:
            if not out or ti - out[-1] >= sep:
                out.append(int(ti))
            armed = False
        elif x < alarm - rearm:
            armed = True
    return out


def _water_station(args):
    s, rise, seeds = args
    name, lat, lon, tt, lv = data.wsc()[s]
    names = ["fixed_alarm", "fixed_warning", "lentus"]
    res = {"events": 0, "months": 0.0, "lead": {n: [] for n in names}, "late": {n: 0 for n in names},
           "missed": {n: 0 for n in names}, "fa": {n: 0 for n in names}}
    t = ((tt - tt[0]) / np.timedelta64(1, "s")).astype(int)
    base = float(np.median(lv[t < 3 * 86400]))
    alarm, mount, warn = base + rise, base + 1.6, base + rise / 2
    cross = crossings(t, lv, alarm)
    for seed in seeds:
        rng = np.random.default_rng([seed, int(rise * 100), *s.encode()])
        dist = sim.jsn_distances(lv, mount, rng)
        det = WaterDetector(mount, alarm)
        al = {n: [] for n in names}
        prev = None
        for i in range(len(lv)):
            d = dist[i]
            lvl = None if d is None else mount - d / 1000
            if lvl is not None and prev is not None:          # naive rules: two readings in a row
                if min(lvl, prev) >= alarm:
                    al["fixed_alarm"].append(int(t[i]))
                if min(lvl, prev) >= warn:
                    al["fixed_warning"].append(int(t[i]))
            prev = lvl
            if det.update(int(t[i]), d).level == 2:
                al["lentus"].append(int(t[i]))
        res["events"] += len(cross)
        res["months"] += (t[-1] - t[0]) / (30 * 86400)
        for n in names:
            runs = _runs(al[n])
            for c in cross:
                before = [r for r in runs if c - 6 * 3600 <= r[0] <= c and r[1] >= c - 1800]
                after = [r for r in runs if c < r[0] <= c + 3600]
                if before:
                    res["lead"][n].append((c - before[0][0]) / 60)
                elif after:
                    res["late"][n] += 1
                else:
                    res["missed"][n] += 1
            for r in runs:
                if not any(r[0] - 6 * 3600 <= c <= r[1] + 3 * 3600 for c in cross):
                    res["fa"][n] += 1
    return res


@dataclass
class WaterScore:
    events: int = 0
    seeds: int = 0
    lead: dict = field(default_factory=dict)
    missed: dict = field(default_factory=dict)
    late: dict = field(default_factory=dict)
    fa: dict = field(default_factory=dict)
    months: float = 0.0


def run_water(rise: float, seeds=range(10), workers: int = 1):
    jobs = [(s, rise, list(seeds)) for s in data.wsc()]
    if workers > 1:
        from multiprocessing import Pool
        with Pool(workers) as pool:
            parts = pool.map(_water_station, jobs)
    else:
        parts = [_water_station(j) for j in jobs]
    ws = WaterScore(seeds=len(list(seeds)))
    for nm in ["fixed_alarm", "fixed_warning", "lentus"]:
        ws.lead[nm] = sum((p["lead"][nm] for p in parts), [])
        ws.missed[nm] = sum(p["missed"][nm] for p in parts)
        ws.late[nm] = sum(p["late"][nm] for p in parts)
        ws.fa[nm] = sum(p["fa"][nm] for p in parts)
    ws.events = sum(p["events"] for p in parts)
    ws.months = sum(p["months"] for p in parts)
    return ws


def _med(x):
    return f"{np.median(x):.0f}" if x else "n/a"


def fire_table(sc: FireScore, label: str):
    names = {"smoke_naive": f"PM2.5 over {NAIVE_PM:.0f} ug/m3 (naive)", "smoke": "Lentus smoke (own baseline vs neighbours)",
             "heat_naive": f"Hottest pixel over {NAIVE_HOT:.0f} C (naive)", "heat": "Lentus heat (time-of-day norm, persist, grow)",
             "fused": "Lentus fused (heat, smoke, or both at watch)"}
    rows = [f"### {label}: {sc.fires} fires", "",
            "| Method | Fires caught within 6 h | Median minutes from ignition | Median fire radius at alert (m) | False alerts per node-day, clear days | False alerts per node-day, haze days |",
            "|---|---|---|---|---|---|"]
    for m in METHODS:
        c, cd, h, hd = sc.fa[m]
        caught = sc.fires - sc.missed[m]
        rows.append(f"| {names[m]} | {caught} of {sc.fires} | {_med(sc.lead[m])} | {_med(sc.radius[m]) if sc.radius[m] else 'n/a'} | "
                    f"{c / cd if cd else 0:.2f} | {(h / hd if hd else 0):.2f} |")
    rows.append("")
    rows.append(f"Node-days scored: {sc.fa['smoke'][1]:.0f} clear and {sc.fa['smoke'][3]:.0f} haze for smoke (11 nodes); "
                f"{sc.fa['heat'][1]:.0f} clear and {sc.fa['heat'][3]:.0f} haze for heat and fused (4 camera nodes).")
    return rows


def water_table(ws: WaterScore, rise: float):
    names = {"fixed_alarm": "Fixed level: alert at the alarm level (2 readings in a row)",
             "fixed_warning": f"Fixed level: alert at half way, {100 * rise / 2:.0f} cm (2 readings in a row)",
             "lentus": "Lentus (rate of rise, forecast to the alarm)"}
    n = max(1, ws.events)
    rows = [f"### Alarm level {100 * rise:.0f} cm above dry weather: {ws.events // max(1, ws.seeds)} real crossings x {ws.seeds} noise seeds", "",
            "| Method | Warned before the crossing | Median warning (minutes) | Late, within 1 h after | Missed | False alerts per gauge-month |",
            "|---|---|---|---|---|---|"]
    for nm in ["fixed_alarm", "fixed_warning", "lentus"]:
        rows.append(f"| {names[nm]} | {100 * len(ws.lead[nm]) / n:.0f} % | {_med(ws.lead[nm])} | {100 * ws.late[nm] / n:.0f} % | "
                    f"{100 * ws.missed[nm] / n:.0f} % | {ws.fa[nm] / ws.months:.2f} |")
    return rows + [""]


DEV_STARTS = list(range(0, 41, 4))          # day 0 = 1 May 2023
TEST_STARTS = list(range(46, 147, 4))


def main(quick: bool = False, out: str | None = "reports/BENCHMARK.md", workers: int = 4):
    t0 = time.time()
    dev = TEST_STARTS[:3] if quick else DEV_STARTS
    test = TEST_STARTS[:3] if quick else TEST_STARTS
    sdev = run_fire(dev, 1000, workers) if not quick else None
    stest = run_fire(test, 5000, workers)
    seeds = range(2) if quick else range(10)
    w30, w50 = run_water(0.30, seeds, workers), run_water(0.50, seeds, workers)
    rows = [*fire_table(stest, "Fire, TEST windows (16 June to 30 September 2023)")]
    if sdev:
        rows += ["", *fire_table(sdev, "Fire, DEV windows (1 May to 16 June 2023, used for tuning)")]
    rows += ["", *water_table(w30, 0.30), *water_table(w50, 0.50)]
    rows.append(f"Run time {time.time() - t0:.0f} s.")
    text = "\n".join(rows)
    print(text)
    if out and not quick:
        with open(out, "w") as f:
            f.write(HEADER + text + "\n" + FOOTER)
    return stest, w30, w50


HEADER = """# Lentus Eye benchmark

Generated by `lentus eval`. Every number below comes from this command; rerun it to check them.

## What is real and what is simulated

* **Real:** hourly PM2.5 from 11 NAPS air-quality stations around Toronto, 1 May to 30 September 2023
  (Environment and Climate Change Canada). That season had the Quebec wildfire smoke, so the background
  includes days of regional haze over 100 ug/m3. Each simulated node sits at a real station and breathes
  that station's air.
* **Real:** 5-minute water levels from 7 Water Survey of Canada gauges in southern Ontario, November 2026,
  the only month of 5-minute data the real-time service keeps.
* **Simulated:** the fire, its smoke plume, the thermal scene (grass, trees, rocks, sky, sun, cloud, night
  cooling, sun glints), local smoke nuisances such as a barbecue, and the sensor noise of the SPS30,
  MLX90640 and JSN-SR04T. The detectors never see the simulator's internals, only packets a real node
  would send.

## How it is scored

* **Fires:** each scenario is 6 days at one of the real stations, with 11 particle nodes and 4 camera nodes.
  The detectors learn for 4 days; a fire starts at a random time in the first 30 hours of day 5, 250 to
  900 m from one camera, spreading 0.05 to 0.6 m/min. A fire counts as caught if an alert names it within
  6 hours. Any other alert is false, counted per node-day, split into clear days and haze days (Toronto
  median PM2.5 over 25 ug/m3).
* **Split:** detector settings were chosen on DEV fires starting in May and early June. TEST fires start
  from mid June to September, and were run once with the settings frozen.
* **Water:** each gauge's real record is replayed through the simulated ultrasonic sensor (noise, bogus and
  lost echoes). The alarm level is set a fixed height above the dry-weather level. A warning counts if it
  comes before the first 2 readings at the alarm; "late" means within 1 hour after. Water settings were
  tuned with this same month in view, because no other 5-minute data exists, so treat the water rows as
  a fit, not a held-out test.

"""
FOOTER = """## Limits

* The fire, plume and thermal scene are a model. A real hillside will have warm surfaces and visitors the
  simulator does not have; the roadmap starts with logging one real node for a season before trusting it.
* The fire timing and smoke strength come from simple physics with made-up constants, not from measured
  fires. The comparison between methods is fair (all see the same packets); the absolute minutes are not
  a promise.
* The ESP32-S3's awake current in the power budget is an estimate until a node is measured.
"""
