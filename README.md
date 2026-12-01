# Lentus Eye

A solar sensor post that watches a hillside for a new fire and a stream for a flash flood, and says why it
raised each alert.

Each node has a thermal camera looking at the slope, a particle sensor sniffing the air, and an ultrasonic
sensor pointed down at a culvert or creek. Every 5 minutes it sends a 26-byte report and a coarse thermal frame
over LoRa. The gateway software turns those into three detectors and one fused alert, each with a plain reason:

```
2023-06-30 06:45  node 1  FIRE [heat] (+15 min from ignition): heat: 2-pixel hotspot near row 13 col 1,
                  +17.1 K over its usual for this time of day, seen 3 frames, growing
2023-06-30 07:45  node 1  FLOOD [water]: water: rising 34 cm/h, 18 cm below the alarm level:
                  reaches it in about 32 min
```

(That is `lentus demo`: a simulated fire on a real day of 2023 air quality, and a real November 2026 creek
level replayed through the simulated sensor.)

## How it compares with fixed thresholds

The usual rules are "PM2.5 over 35 ug/m3" and "a pixel over 60 C". They fire on days of regional
wildfire haze and on every sunny rock. On real Toronto air from the 2023 smoke season and a simulated fire
scene ([reports/BENCHMARK.md](reports/BENCHMARK.md), TEST fires, settings frozen beforehand):

| TEST fires, 16 June to 30 September 2023 (26 fires) | Caught within 6 h | Median minutes to alert | False alerts per node-day, clear | False alerts per node-day, haze |
|---|---|---|---|---|
| PM2.5 over 35 ug/m3 | 25 of 26 | 10 | 0.22 | 1.45 |
| Lentus smoke | 25 of 26 | 50 | 0.15 | 0.36 |
| Hottest pixel over 60 C | 26 of 26 | 30 | 0.98 | 0.82 |
| **Lentus heat** | **26 of 26** | **15** | **0.15** | **0.22** |
| Lentus fused (heat, smoke, or both) | 26 of 26 | 12 | 0.35 | 0.52 |

The heat detector is the clear win: twice as fast as the hot-pixel rule with a sixth of its false alerts on
clear days. The smoke detector trades speed for quiet: it cuts haze-day false alerts from 1.45 to 0.36 per
node, but a node right next to a fire still alerts 40 minutes later than the plain 35 ug/m3 rule.

Three ideas do that:

1. **Smoke is judged against the neighbours.** A node compares its own excess over its 24-hour baseline with
   the median excess of the other nodes within 60 km. Regional haze lifts everyone and cancels; a local fire
   lifts one node. The bar rises on days the neighbours disagree with each other.
2. **Heat is judged against the same pixel at the same time of day.** Each pixel learns what it normally reads
   at this hour, scaled by how sunny the scene is, so a rock that bakes every afternoon is not news. A
   candidate must then persist and grow; a sun glint that vanishes is remembered and ignored when it comes
   back the next day.
3. **Water is judged by its rate.** A median-filtered level and a robust slope give a forecast to the alarm
   level, so a fast rise can warn before the water gets halfway:

| Alarm 50 cm above dry weather (9 real crossings x 10 noise seeds) | Warned before | Median warning | False alerts per gauge-month |
|---|---|---|---|
| Fixed rule at the alarm level | 8 % | 0 min | 0.03 |
| Fixed rule at half way (25 cm) | 100 % | 40 min | 0.91 |
| Lentus rate forecast | 89 % | 55 min | 1.06 |

This one is a trade, not a win: when the forecast warns, it warns 15 minutes earlier than the half-way rule,
but it misses the slow rises the half-way rule catches and raises slightly more false alerts. At a 30 cm
alarm the gap is wider (91 % warned at 35 min and 2.12 false alerts a month, against 99 % at 25 min and
1.41).

The water rows are a fit, not a held-out test: November 2026 is the only month of 5-minute levels the
real-time service keeps, and the settings were tuned with it in view. The benchmark file says what else is
simulated and what that means.

## Run it

```bash
pip install -e ".[dev]"
lentus demo                 # one fire and one flood, through real packets and the gateway
lentus eval --workers 6     # the benchmark (slow: tens of minutes)
lentus power                # the node's power budget
pytest -q                   # 30 tests
```

With hardware, flash `firmware/gateway` to a Feather with a radio, plug it in, and run:

```bash
pip install -e ".[gateway]"
lentus gateway --serial /dev/ttyACM0 --config nodes.json
```

`nodes.json` gives each node's position, UTC offset and how far below the ultrasonic sensor the alarm level is.

## Hardware

About C$405 per node: an Adafruit ESP32-S3 Feather, an MLX90640 thermal camera (55 degree), a Sensirion SPS30,
a JSN-SR04T waterproof ultrasonic sensor, an RFM95W 915 MHz radio, a bq24074 solar charger, a 6600 mAh pack and
a 6 V panel. The node uses 805 mAh a day (3.0 Wh), runs 8.2 days with no sun and needs 0.8 hours of full sun a
day. See [docs/HARDWARE.md](docs/HARDWARE.md) for parts, wiring and setup, and
[docs/ROADMAP.md](docs/ROADMAP.md) for what is next. A picture-by-picture assembly manual is in the Hardware
Build Book.

## Safety

**Never start a fire to test this.** Test the camera with a cup of hot water and the particle sensor with a
puff of flour dust tapped near its inlet. The detectors were built and scored in the simulator. Lentus Eye is a
student project, not a certified fire or flood warning system: an alert is a reason to look, and a missing
alert is not a reason to relax.

## Data

* NAPS hourly PM2.5, 2023, Environment and Climate Change Canada (Open Government Licence, Canada).
* Water Survey of Canada real-time hydrometric data, via api.weather.gc.ca (Open Government Licence, Canada).
