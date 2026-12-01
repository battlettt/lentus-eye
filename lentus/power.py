"""Daily energy budget of one node, from the makers' figures. Run `lentus power`.

Every figure has its source. The ESP32-S3's awake current is the one estimate here (no datasheet figure for this
exact board and workload); measure it with a USB power meter on the first build and put the real number in.
"""
from __future__ import annotations

from .lora import FRAME_SIZE, REPORT_SIZE, airtime_s

CYCLES = 288                    # one report every 5 minutes
BATT_V = 3.7
BOOST_EFF = 0.85                # assumed for the TPS61023 at about 60 mA

ITEMS = [
    # name, battery-side mA, hours a day, source
    ("MLX90640 camera, always on", 20.0, 24.0,
     "Melexis datasheet: 20 mA typical at 3.3 V. Kept on because it needs up to 4 min to settle after power-up"),
    ("SPS30 fan and laser, 30 s per cycle", 55 * 5.0 / (BATT_V * BOOST_EFF), CYCLES * 30 / 3600,
     "Sensirion datasheet: 55 mA typical at 5 V while measuring; 30 s is its start-up time at low particle counts"),
    ("JSN-SR04T, 1 s per cycle", 8 * 5.0 / (BATT_V * BOOST_EFF), CYCLES * 1 / 3600,
     "Maker's V3.0 sheet: under 8 mA working current"),
    ("ESP32-S3 awake, 32 s per cycle", 40.0, CYCLES * 32 / 3600, "ESTIMATE: measure on the first build"),
    ("RFM95W sending at +17 dBm", 87.0, CYCLES * (airtime_s(REPORT_SIZE) + 4 * airtime_s(FRAME_SIZE)) / 3600,
     "SX1276 datasheet: 87 mA at +17 dBm; airtime at SF7, 125 kHz from the packet sizes"),
    ("Feather ESP32-S3 deep sleep", 0.1, 24.0, "Adafruit: about 100 uA from the battery in deep sleep"),
]
BATTERY_MAH = 6600              # Adafruit 3.7 V 6600 mAh pack (three 18650 cells)
PANEL_W = 6.0


def budget():
    rows = [(n, ma, h, ma * h, src) for n, ma, h, src in ITEMS]
    total = sum(r[3] for r in rows)
    return rows, total


def main():
    rows, total = budget()
    print(f"{'item':38} {'mA':>7} {'h/day':>7} {'mAh/day':>8}")
    for n, ma, h, mah, _ in rows:
        print(f"{n:38} {ma:7.1f} {h:7.2f} {mah:8.0f}")
    wh = total * BATT_V / 1000
    print(f"{'total':38} {'':7} {'':7} {total:8.0f}   ({wh:.1f} Wh a day)")
    print(f"6600 mAh battery alone: {BATTERY_MAH / total:.1f} days with no sun")
    print(f"6 W panel: needs {wh / (PANEL_W * 0.6):.1f} hours of full sun a day at 60 % overall efficiency")
    print(f"LoRa airtime per cycle: {airtime_s(REPORT_SIZE) + 4 * airtime_s(FRAME_SIZE):.2f} s "
          f"(longest packet {airtime_s(FRAME_SIZE) * 1000:.0f} ms)")
