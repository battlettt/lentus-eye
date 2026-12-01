"""lentus: command line."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time

import numpy as np


def cmd_demo(a):
    """One simulated scenario sent through real packets and the gateway: what an operator would see."""
    from . import data, lora, sim
    from .gateway import Gateway
    rng = np.random.default_rng(a.seed)
    day0, days = a.day, 6
    n = days * 288
    ids, amb = sim.ambient_pm(day0, days, rng)
    st = data.naps()[0]
    w = sim.weather(rng, days, 121 + day0)
    scene = sim.Scene(rng)
    frames = scene.frames(w, rng)
    start = 4 * 288 + int(rng.integers(0, 24 * 12))
    fire = sim.make_fire(rng, scene, start, n)
    sim.burn(frames, scene, fire)
    pm = amb + sim.nuisances(rng, len(ids), n)
    pm[0] += sim.plume(fire, scene, n, rng)
    meas = sim.sps30(pm, rng)
    name, _, _, tt, lv = data.wsc()[a.station]
    base = float(np.median(lv[:864]))
    level = np.interp(np.arange(n), np.arange(len(lv)), lv) - base       # November's stream, replayed
    dist = sim.jsn_distances(level, 1.6, rng)
    cfg = {"nodes": {str(k + 1): {"lat": st[i][1], "lon": st[i][2], "utc_offset_h": -5} for k, i in enumerate(ids)}}
    cfg["nodes"]["1"]["alarm_distance_m"] = 1.6 - a.rise
    gw = Gateway(cfg)
    t0 = int(dt.datetime(2023, 5, 1, tzinfo=dt.timezone(dt.timedelta(hours=-5))).timestamp()) + day0 * 86400
    t_ign = t0 + start * 300
    print(f"node 1: camera, smoke and water (stream: {name}, November 2026 levels replayed); nodes 2-{len(ids)}: smoke only")
    print(f"fire starts {fmt(t_ign)} at row {fire.row} col {fire.col}, {scene.dist[fire.row]:.0f} m away, edge spreading {fire.speed:.2f} m/min")
    for i in range(n):
        t = t0 + i * 300
        for k in range(len(ids)):
            fl = lora.F_SPS30 | (lora.F_MLX | lora.F_JSN if k == 0 else 0)
            pm25 = None if np.isnan(meas[k, i]) else float(meas[k, i])
            if pm25 is None:
                fl &= ~lora.F_SPS30
            r = lora.Report(k + 1, i, t, 3900, fl, None, pm25, None, dist[i] if k == 0 else None,
                            float(w.air[i]), float(frames[i].max()) if k == 0 else None)
            alerts = gw.feed(lora.pack_report(r))
            if k == 0:
                for b in lora.pack_frame(1, i, frames[i]):
                    alerts += gw.feed(b)
            for al in alerts:
                if t0 + 4 * 86400 <= al.t <= t_ign + 6 * 3600:
                    lag = f" ({(al.t - t_ign) / 60:+.0f} min from ignition)" if al.kind == "fire" and al.node == 1 else ""
                    print(f"{fmt(al.t)}  node {al.node}  {al.kind.upper()} [{al.basis}]{lag}: {al.reason}")
    print("(alerts after 6 hours of fire are not shown)")


def fmt(t):
    return dt.datetime.fromtimestamp(t, dt.timezone(dt.timedelta(hours=-5))).strftime("%Y-%m-%d %H:%M")


def cmd_eval(a):
    from . import eval as ev
    ev.main(quick=a.quick, workers=a.workers)


def cmd_power(a):
    from . import power
    power.main()


def cmd_decode(a):
    from . import lora
    p = lora.unpack(bytes.fromhex(a.hex))
    print("bad CRC or unknown packet" if p is None else p)


def cmd_gateway(a):
    from .gateway import Gateway, parse_rx, serial_lines
    gw = Gateway.from_file(a.config)
    for line in serial_lines(a.serial):
        raw = parse_rx(line)
        if raw is None:
            continue
        for al in gw.feed(raw, time.time()):
            print(json.dumps({"time": fmt(al.t), "node": al.node, "kind": al.kind, "basis": al.basis, "reason": al.reason}), flush=True)


def cmd_fetch_water(a):
    """Saves the last 30 days of 5-minute levels for a Water Survey of Canada station (public, no key)."""
    import csv
    import urllib.request
    url = ("https://api.weather.gc.ca/collections/hydrometric-realtime/items?f=json&limit=10000"
           f"&STATION_NUMBER={a.station}&properties=DATETIME,LEVEL")
    feats = json.load(urllib.request.urlopen(url, timeout=120))["features"]
    with open(a.out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["station", "time_utc", "level_m"])
        for x in sorted(feats, key=lambda x: x["properties"]["DATETIME"]):
            p = x["properties"]
            if p["LEVEL"] is not None:
                w.writerow([a.station, p["DATETIME"][:16], f"{p['LEVEL']:.3f}"])
    print(f"{len(feats)} readings to {a.out}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="lentus", description="Wildfire and flash-flood early warning from solar LoRa nodes.")
    sp = ap.add_subparsers(dest="cmd", required=True)
    d = sp.add_parser("demo", help="one simulated scenario through real packets and the gateway")
    d.add_argument("--seed", type=int, default=3)
    d.add_argument("--day", type=int, default=56, help="first day, counted from 1 May 2023")
    d.add_argument("--station", default="02HC013")
    d.add_argument("--rise", type=float, default=0.30, help="alarm level above dry weather, m")
    d.set_defaults(f=cmd_demo)
    e = sp.add_parser("eval", help="the benchmark; writes reports/BENCHMARK.md")
    e.add_argument("--quick", action="store_true")
    e.add_argument("--workers", type=int, default=4)
    e.set_defaults(f=cmd_eval)
    sp.add_parser("power", help="daily energy budget").set_defaults(f=cmd_power)
    x = sp.add_parser("decode", help="decode one packet given as hex")
    x.add_argument("hex")
    x.set_defaults(f=cmd_decode)
    g = sp.add_parser("gateway", help="read the gateway board over USB serial and print alerts as JSON lines")
    g.add_argument("--serial", required=True)
    g.add_argument("--config", required=True)
    g.set_defaults(f=cmd_gateway)
    fw = sp.add_parser("fetch-water", help="download 30 days of a WSC gauge's 5-minute levels")
    fw.add_argument("station")
    fw.add_argument("--out", default="levels.csv")
    fw.set_defaults(f=cmd_fetch_water)
    a = ap.parse_args(argv)
    a.f(a)


if __name__ == "__main__":
    main(sys.argv[1:])
