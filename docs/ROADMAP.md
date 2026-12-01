# Roadmap

## Done (v0.1)
* LoRa packet format with CRC-16, frame chunking, airtime check; node and gateway firmware.
* Smoke detector: own 24 h baseline against the median of neighbouring nodes, bar raised when neighbours disagree.
* Heat detector: per-pixel norm for the time of day scaled by how sunny the scene is, sky mask, tracking,
  persistence and growth, sun-glint memory.
* Water detector: blind-zone and spike handling, Theil-Sen and 10-minute rate, forecast to an alarm level.
* Fusion with reasons; gateway; benchmark on real NAPS PM2.5 (2023 smoke season) and real Water Survey of Canada
  levels (November 2026) against fixed-threshold rules.

## Next
1. **Build one node and log it for a season.** The thermal scene, the plume and the local nuisances are all
   simulated. A real hillside will have its own surprises (wet rock at dawn, vehicles, animals). Log raw frames
   for two weeks before trusting any alert.
2. **Measure the ESP32-S3's awake current** and replace the 40 mA estimate in `lentus/power.py`.
3. **Water: more data.** The benchmark has one month of 5-minute levels because that is all the real-time
   service keeps. Run `lentus fetch-water` every month to build an archive, then re-tune and re-test on months
   the parameters have never seen.
   The benchmark also shows the rate forecast misses slow rises that a plain half-way level rule catches;
   alerting on either one is the obvious next thing to test.
4. **Range test** at spreading factor 7 from the real post, and fall back to SF9 with smaller frame chunks if the
   link margin is thin.
5. **Fire spreading toward a node**: use the bearing of the hotspot and the wind (from a cheap anemometer or a
   public forecast) to tell a crew which way it is moving.
6. **Several smoke-affected nodes**: a fire between two nodes lifts both, which makes them each other's
   "region". Use node geometry to recognise a plume crossing a line of nodes.
7. **Over-the-air settings** (alarm level, camera off outside fire season) through a small downlink after each report.
