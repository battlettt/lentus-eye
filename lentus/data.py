"""The real public data in data/, loaded once.

* naps_pm25_gta_2023.csv: hourly PM2.5 (ug/m3, hour ending, local standard time) at 11 Greater Toronto Area
  stations of Environment and Climate Change Canada's National Air Pollution Surveillance (NAPS) programme,
  1 May to 30 September 2023. That summer's Quebec and Ontario wildfires blew smoke over Toronto (6 to 8 June,
  28 to 30 June). Source: data-donnees.az.ec.gc.ca, file PM25_2023.csv. Missing hours are blank.
* wsc_levels_nov2026.csv: 5-minute water level (m, UTC) at 7 Water Survey of Canada gauges on small, fast
  southern Ontario streams, 1 to 30 November 2026. Source: api.weather.gc.ca, collection hydrometric-realtime.
  Real-time data is provisional and only kept online for 30 days, so it is saved here.
"""
from __future__ import annotations

import csv
import datetime as dt
import math
from functools import lru_cache
from pathlib import Path

import numpy as np

DATA = Path(__file__).resolve().parent.parent / "data"


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(a))


@lru_cache(maxsize=1)
def naps():
    """(stations {id: (city, lat, lon)}, t0 datetime, hourly array [station, hour] with NaN gaps)."""
    st = {r["naps_id"]: (r["city"], float(r["lat"]), float(r["lon"])) for r in csv.DictReader(open(DATA / "naps_stations.csv"))}
    ids = sorted(st)
    t0 = dt.datetime(2023, 5, 1, 1)
    n = int((dt.datetime(2023, 10, 1, 0) - t0).total_seconds() // 3600) + 1
    a = np.full((len(ids), n), np.nan)
    for r in csv.DictReader(open(DATA / "naps_pm25_gta_2023.csv")):
        if r["pm25_ugm3"]:
            h = int((dt.datetime.fromisoformat(r["time_lst_hour_ending"]) - t0).total_seconds() // 3600)
            a[ids.index(r["naps_id"]), h] = float(r["pm25_ugm3"])
    return {i: st[i] for i in ids}, t0, a


@lru_cache(maxsize=1)
def wsc():
    """{station: (name, lat, lon, times datetime64[m] array, level m array)}."""
    meta = {r["station"]: (r["name"], float(r["lat"]), float(r["lon"])) for r in csv.DictReader(open(DATA / "wsc_stations.csv"))}
    rows: dict[str, list] = {s: [] for s in meta}
    for r in csv.DictReader(open(DATA / "wsc_levels_nov2026.csv")):
        rows[r["station"]].append((r["time_utc"], float(r["level_m"])))
    out = {}
    for s, v in rows.items():
        t = np.array([x[0] for x in v], dtype="datetime64[m]")
        out[s] = meta[s] + (t, np.array([x[1] for x in v]))
    return out
