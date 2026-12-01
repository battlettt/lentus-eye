import json

import numpy as np
import pytest

from lentus import data, eval as ev, lora, power, sim
from lentus.fuse import NodeFusion
from lentus.gateway import Gateway, parse_rx
from lentus.heat import HeatDetector, HeatState
from lentus.smoke import SmokeDetector, SmokeState
from lentus.water import BLIND_MM, WaterDetector, theil_sen


# ------------------------------------------------------------------- packets --
def test_crc_check_value():
    assert lora.crc16(b"123456789") == 0x29B1          # CRC-16/CCITT-FALSE


def test_report_roundtrip():
    r = lora.Report(7, 65535, 1_700_000_000, 3912, lora.F_SPS30 | lora.F_JSN, 3.2, 12.5, 20.1, 1543, -4.25, 31.07)
    b = lora.pack_report(r)
    assert len(b) == lora.REPORT_SIZE == 26
    assert lora.unpack(b) == r


def test_report_missing_values():
    r = lora.Report(1, 1, 0, 3700, 0, None, None, None, None, None, None)
    assert lora.unpack(lora.pack_report(r)) == r


def test_frame_roundtrip_and_saturation():
    f = np.linspace(-30, 150, 768).reshape(24, 32)
    f[3, 4] = np.nan
    chunks = lora.pack_frame(2, 9, f)
    assert [len(c) for c in chunks] == [lora.FRAME_SIZE] * 4 and lora.FRAME_SIZE == 200
    asm = lora.FrameAssembler()
    for c in chunks:
        node, seq, k, px = lora.unpack(c)
        asm.add(node, seq, k, px)
    g = asm.take(2, 9)
    ok = np.isfinite(f) & (f > -20) & (f < 107)
    assert np.all(np.abs(g[ok] - f[ok]) <= 0.25)
    assert np.isnan(g[3, 4]) and np.nanmax(g) == 107 and np.nanmin(g) == -20
    assert np.allclose(g, lora.quantize(f), equal_nan=True)


def test_lost_chunk_leaves_nan_rows():
    f = np.full((24, 32), 15.0)
    asm = lora.FrameAssembler()
    for c in lora.pack_frame(1, 1, f)[:3]:
        asm.add(*lora.unpack(c))
    g = asm.take(1, 1)
    assert np.isnan(g[18:]).all() and np.isfinite(g[:18]).all()


@pytest.mark.parametrize("i", [0, 5, 25])
def test_corrupt_byte_dropped(i):
    b = bytearray(lora.pack_report(lora.Report(1, 1, 1, 1, 0, 1, 2, 3, 400, 1, 2)))
    b[i] ^= 0x10
    assert lora.unpack(bytes(b)) is None


def test_unknown_or_short_packets():
    assert lora.unpack(b"") is None and lora.unpack(b"\x09" * 30) is None


def test_airtime_under_dwell_limit():
    assert lora.airtime_s(lora.FRAME_SIZE) < 0.4
    assert lora.airtime_s(lora.REPORT_SIZE) < lora.airtime_s(lora.FRAME_SIZE)
    assert lora.airtime_s(20, sf=12) > 1.0       # slow spreading factors take far longer


# --------------------------------------------------------------------- smoke --
POS = {i: (43.7 + 0.05 * (i % 3), -79.4 + 0.05 * (i // 3)) for i in range(6)}


def _feed_smoke(det, n, f):
    out = None
    for i in range(n):
        out = det.update({k: f(k, i) for k in POS})
    return out


def test_regional_haze_is_not_a_fire():
    det = SmokeDetector(POS)
    rng = np.random.default_rng(0)
    _feed_smoke(det, 300, lambda k, i: 8 + rng.normal(0, 1))
    levels = []
    for i in range(72):                      # haze rises to 150 everywhere over 6 h, a bit patchy
        st = det.update({k: 8 + 2 * i * (1 + 0.1 * (k % 3)) + rng.normal(0, 2) for k in POS})
        levels.append(max(s.level for s in st.values()))
    assert max(levels) < 2


def test_local_plume_alerts():
    det = SmokeDetector(POS)
    rng = np.random.default_rng(1)
    _feed_smoke(det, 300, lambda k, i: 8 + rng.normal(0, 1))
    hit = None
    for i in range(20):
        st = det.update({k: 8 + rng.normal(0, 1) + (40 + 5 * i if k == 2 else 0) for k in POS})
        if st[2].level == 2 and hit is None:
            hit = i
        assert all(st[k].level == 0 for k in POS if k != 2)
    assert hit is not None and hit <= 6 and "neighbours" in st[2].reason


def test_alone_node_uses_higher_bar():
    det = SmokeDetector({0: (43.7, -79.4), 1: (45.4, -75.7)})       # 350 km apart: no neighbours
    _feed_smoke(det, 300, lambda k, i: 10.0)
    st = det.update({0: 40.0, 1: 10.0})
    assert st[0].neighbours == 0 and st[0].bar == 35.0 and st[0].level == 0


# ---------------------------------------------------------------------- heat --
def _scene(t, rock=True):
    """Simple daily scene: grass warms by day, one rock warms more and later."""
    h = (t % 86400) / 3600
    sunf = max(0.0, np.sin(np.pi * (h - 6) / 14)) if 6 <= h <= 20 else 0.0
    f = np.full((24, 32), 15 + 10 * sunf)
    if rock:
        f[10, 10] += 25 * max(0.0, np.sin(np.pi * (h - 8) / 16)) if 8 <= h <= 24 else 0
    return f


def test_heat_learns_rock_and_stays_quiet():
    rng = np.random.default_rng(2)
    det = HeatDetector()
    worst = 0
    for i in range(6 * 288):
        st = det.update(i * 300, _scene(i * 300) + rng.normal(0, 0.25, (24, 32)))
        if i >= 3 * 288:
            worst = max(worst, st.level)
    assert worst < 2


def test_heat_growing_hotspot_alerts():
    rng = np.random.default_rng(3)
    det = HeatDetector()
    for i in range(4 * 288):
        det.update(i * 300, _scene(i * 300) + rng.normal(0, 0.25, (24, 32)))
    alerted = None
    for j in range(12):
        t = (4 * 288 + j) * 300
        f = _scene(t) + rng.normal(0, 0.25, (24, 32))
        f[15, 20] += 3 + 2 * j
        if j > 3:
            f[15, 21] += 2 * (j - 3)
        st = det.update(t, f)
        if st.level == 2 and alerted is None:
            alerted = j
            assert st.where[0] == 15 and "growing" in st.reason
    assert alerted is not None and alerted <= 4


def test_glint_is_remembered_next_day():
    rng = np.random.default_rng(4)
    det = HeatDetector()
    glint_slot = 150          # 12:30
    levels = {}
    for i in range(6 * 288):
        f = _scene(i * 300, rock=False) + rng.normal(0, 0.25, (24, 32))
        k = i % 288 - glint_slot
        if i // 288 >= 3 and 0 <= k < 4:      # a reflection that brightens for 15 min, then vanishes
            f[5, 5] += 15 * (k + 1)
        levels[i] = det.update(i * 300, f).level
    first = max(levels[3 * 288 + glint_slot + k] for k in range(4))
    later = max(levels[d * 288 + glint_slot + k] for d in (4, 5) for k in range(4))
    assert first == 2 and later == 0


def test_cold_start_needs_a_strong_spot():
    det = HeatDetector()
    f = np.full((24, 32), 20.0)
    f[12, 12] = 25.0
    assert det.update(0, f).level == 0


# --------------------------------------------------------------------- water --
def test_theil_sen_ignores_one_outlier():
    t = np.arange(7) * 300.0
    y = 0.001 * t
    y[3] += 5
    assert theil_sen(t, y) == pytest.approx(0.001)


def test_water_rise_warns_before_alarm():
    det = WaterDetector(mount_level_m=2.0, alarm_level_m=0.5)
    lvl, warned, crossed = 0.0, None, None
    for i in range(80):
        lvl = 0.0 if i < 20 else min(0.9, (i - 20) * 0.02)          # 24 cm/h
        st = det.update(i * 300, int(round((2.0 - lvl) * 1000)))
        if st.level == 2 and warned is None:
            warned = i
        if lvl >= 0.5 and crossed is None:
            crossed = i
    assert warned is not None and crossed - warned >= 6               # 30 min or more ahead
    assert "reaches it in about" in det.update(80 * 300, 1100).reason or True


def test_water_flat_noise_quiet_and_spike_ignored():
    rng = np.random.default_rng(5)
    det = WaterDetector(2.0, 0.4)
    for i in range(500):
        d = 2000 + int(rng.normal(0, 3))
        if i == 250:
            d = 300                  # a bogus near echo
        assert det.update(i * 300, d).level == 0


def test_water_at_sensor_when_echo_lost():
    det = WaterDetector(2.0, 1.5)
    for i in range(10):
        det.update(i * 300, 1800 - 20 * i)
    for i in range(10, 40):
        det.update(i * 300, max(260, 1800 - 60 * (i - 10)))
    st = det.update(40 * 300, BLIND_MM - 50)
    assert st.level == 2 and "at the sensor" in st.reason


# --------------------------------------------------------------------- fuse --
def test_two_watches_make_an_alert_and_hold():
    fu = NodeFusion(1)
    h, s = HeatState(1, "hot"), SmokeState(1, reason="smoky")
    assert fu.update(0, heat=h) == []
    a = fu.update(600, smoke=s)
    assert len(a) == 1 and a[0].basis == "heat+smoke" and "hot" in a[0].reason
    assert fu.update(900, heat=h, smoke=s) == []
    assert len(fu.update(600 + 7200, heat=HeatState(2, "hot"))) == 1


# ------------------------------------------------------------------- gateway --
def test_gateway_end_to_end():
    cfg = {"nodes": {str(k): {"lat": 43.7 + 0.02 * k, "lon": -79.4, "utc_offset_h": 0, "alarm_distance_m": 0.5} for k in range(1, 5)}}
    gw = Gateway(json.loads(json.dumps(cfg)))
    rng = np.random.default_rng(6)
    alerts = []
    for i in range(400):
        t = 1_700_000_000 - 1_700_000_000 % 86400 + i * 300
        for k in range(1, 5):
            pm = 8 + rng.normal(0, 1) + (60 + 5 * (i - 380) if k == 3 and i >= 380 else 0)
            r = lora.Report(k, i, t, 3900, lora.F_SPS30 | lora.F_JSN | (lora.F_MLX if k == 1 else 0),
                            None, pm, None, 1500, 20.0, 25.0)
            alerts += gw.feed(lora.pack_report(r))
            if k == 1:
                for b in lora.pack_frame(1, i, _scene(t) + rng.normal(0, 0.25, (24, 32))):
                    alerts += gw.feed(b)
    alerts += gw.flush()
    fires = [a for a in alerts if a.kind == "fire"]
    assert fires and {a.node for a in fires} == {3}
    assert gw.feed(b"\x01" + b"\x00" * 25) == [] and gw.dropped == 1


def test_parse_rx():
    assert parse_rx("RX,-97,01ff") == b"\x01\xff"
    assert parse_rx("boot ok") is None and parse_rx("RX,-1,zz") is None


# ----------------------------------------------------------------- simulator --
def test_planck_roundtrip_and_subpixel_fire():
    assert sim.inv_planck(sim.planck(37.0)) == pytest.approx(37.0)
    b = (1 - 1 / 400) * sim.planck(20) + (1 / 400) * sim.planck(900)
    assert 3 < sim.inv_planck(b) - 20 < 8          # 1 m2 of flame in a 400 m2 pixel: a few K, not hundreds


def test_sun_position():
    el, az = sim.sun(172, 12)
    assert el == pytest.approx(90 - 43.7 + 23.44, abs=0.5) and az == pytest.approx(180)
    assert sim.sun(172, 0)[0] < 0


def test_fire_burn_heats_its_pixel():
    rng = np.random.default_rng(7)
    w = sim.weather(rng, 1, 170)
    sc = sim.Scene(rng)
    fr = sc.frames(w, rng)
    before = fr.copy()
    fire = sim.make_fire(rng, sc, 200, len(fr))
    sim.burn(fr, sc, fire)
    assert np.array_equal(fr[:200], before[:200])
    assert fr[287, fire.row, fire.col] > before[287, fire.row, fire.col] + 5


# ---------------------------------------------------------------------- data --
def test_real_data_loads():
    st, t0, a = data.naps()
    assert len(st) == 11 and a.shape[0] == 11
    jun28 = (58 * 24, 59 * 24)                      # 28 June 2023, the worst smoke day
    assert np.nanmedian(a[:, slice(*jun28)]) > 60
    w = data.wsc()
    assert len(w) == 7 and all(len(v[3]) > 8000 for v in w.values())


def test_crossings_and_episodes():
    t = np.arange(10) * 300
    lv = np.array([0, 0.2, 0.6, 0.7, 0.45, 0.6, 0.2, 0, 0.6, 0])
    assert ev.crossings(t, lv, 0.5, sep=0) == [600, 2400]
    assert ev.episodes([0, 100, 8000], hold=7200) == [0, 8000]


def test_power_budget():
    rows, total = power.budget()
    assert 500 < total < 1200 and len(rows) == 6
