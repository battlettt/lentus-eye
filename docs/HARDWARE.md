# Lentus Eye hardware

One node is a solar ESP32-S3 board with three sensors and a LoRa radio, on a post where it can see a hillside and
hang over a culvert or stream. A gateway (the same board plus a radio, on USB) hears every node and feeds
`lentus gateway`. Every part and pin below was checked against the maker's datasheet or guide; where a figure is
an estimate, it says so.

## Parts for one node

| # | Part | Why this one | Approx. C$ |
|---|---|---|---|
| 1 | Adafruit ESP32-S3 Feather, 4 MB flash / 2 MB PSRAM (product 5477) | about 100 uA in deep sleep from the battery (Adafruit), a battery gauge (MAX17048 at 0x36 on most boards; some have an LC709203F at 0x0B) and a STEMMA QT port with a power switch (GPIO7) | 25 |
| 2 | Adafruit MLX90640 thermal camera breakout, 55 degree (product 4407) | 32 x 24 pixels, -40 to 300 C. Has its own 3.3 V regulator and level shifting. The 55 degree version (MLX90640BAB) puts more pixels on a distant slope than the 110 degree one | 105 |
| 3 | Sensirion SPS30 particle sensor, with its 5-pin JST ZHR-5 cable | needs 4.5 to 5.5 V; I2C at address 0x69 when SEL is tied to GND; mass precision +-10 ug/m3 below 100 ug/m3 | 70 |
| 4 | JSN-SR04T V3.0 waterproof ultrasonic sensor | sealed probe on a 2.5 m lead; maker states 20 to 600 cm, sellers 21 to 25 cm minimum: the node treats anything under 25 cm as no reading | 15 |
| 5 | Adafruit RFM95W LoRa breakout, 868 or 915 MHz (product 3072) | SX1276 with a 3.3 V regulator and level shifting; the 900 MHz version | 28 |
| 6 | 915 MHz antenna with uFL to SMA pigtail, or a quarter-wave wire, about 8 cm | antenna on before power, always | 15 |
| 7 | Adafruit bq24074 USB / DC / solar charger (product 4755) | charges a 3.7 V cell from a 6 V panel at up to 1 A; its LOAD output never exceeds 4.4 V and prefers the panel over the battery | 22 |
| 8 | 6 V solar panel, 5 to 6 W, with a DC plug (Adafruit's 6 W, product 1525, is no longer stocked) | the budget below needs under 1 hour of full sun a day | 40 |
| 9 | Adafruit 3.7 V 6600 mAh Li-ion pack (product 353), JST-PH | three 18650 cells in parallel; 8 days with no sun at this node's draw | 35 |
| 10 | Adafruit MiniBoost 5 V 1 A, TPS61023 (product 4654) | makes 5 V for the SPS30 and the JSN-SR04T from the battery; EN low is a true disconnect, 0.1 uA | 8 |
| 11 | Resistors: 3 x 10 kOhm, 1 x 20 kOhm | SPS30 bus pull-ups; the echo divider | 1 |
| 12 | IP65 box about 200 x 150 x 100 mm, 3 cable glands, an M12 breather vent, a small rain hood, post clamp | the box keeps the electronics dry; the sensors live outside it | 40 |

About C$405 per node. The gateway is items 1, 5 and 6 plus a USB cable: about C$70.

## Where each sensor goes

* **Thermal camera: outside the box, under a hood.** Glass and clear plastic block the 8 to 14 um band the camera
  sees, so it cannot look through the box's lid. Mount it behind an opening in the hood, pointed at the slope, with
  the sun never directly in view if you can help it (the software learns reflections, but it cannot see past a
  saturated pixel).
* **SPS30: outside, inlet facing down, in a shelter that lets air through.** Keep its metal shield electrically
  floating: the datasheet warns it is tied to GND inside and current through it can damage the sensor. Keep its
  cable under 20 cm (Sensirion recommends UART beyond that).
* **JSN-SR04T probe: on an arm over the water, pointing straight down**, with no walls or branches inside its
  75 degree cone. Mount it so that at the alarm level the water is still well over 25 cm below the probe.
* **Battery and charger: inside the box, out of the sun.** Adafruit says to keep the battery cool.

## Wiring

| From | To | Note |
|---|---|---|
| MLX90640 STEMMA QT | Feather STEMMA QT | SDA GPIO3, SCL GPIO4, powered from GPIO7 (I2C_POWER). The board has pull-ups. Run at 400 kHz: the camera's EEPROM may not be read faster |
| SPS30 pin 1 VDD | MiniBoost 5 V out | |
| SPS30 pin 2 SDA | GPIO5 | 10 kOhm pull-up to GPIO9 |
| SPS30 pin 3 SCL | GPIO6 | 10 kOhm pull-up to GPIO9 |
| SPS30 pin 4 SEL | GND | must be low before or as the sensor powers up, or it starts in UART mode |
| SPS30 pin 5 GND | GND | |
| JSN-SR04T 5V | MiniBoost 5 V out | |
| JSN-SR04T Trig | GPIO11 | 3.3 V trigger; 20 us pulse |
| JSN-SR04T Echo | 10 kOhm to GPIO12, 20 kOhm from GPIO12 to GND | 5 V echo becomes 3.3 V |
| JSN-SR04T GND | GND | |
| MiniBoost VIN, GND, EN | Feather BAT, GND, GPIO10 | 5 V rail on only while measuring |
| RFM95W Vin, GND | Feather 3V, GND | |
| RFM95W SCK, MISO, MOSI | SCK (GPIO36), MI (GPIO37), MO (GPIO35) | |
| RFM95W CS, RST, G0 | GPIO8 (A5), GPIO14 (A4), GPIO15 (A3) | |
| bq24074 BAT | battery pack JST | |
| bq24074 IN (DC jack) | solar panel | |
| bq24074 LOAD +, - | Feather BAT pin, GND | nothing in the Feather's own battery jack |

The SPS30 has its own I2C bus because it allows only 100 kHz, and its pull-ups are fed from GPIO9 so that no
current leaks into it through its data pins while its supply is off.

**Unplug the LOAD wire before connecting USB to flash the board.** The Feather's own charger would otherwise push
current back into the bq24074's output.

## Power budget

From `lentus power`. Each cycle wakes for about 32 s: the SPS30 needs up to 30 s to give stable numbers at low
particle counts.

| Item | mA from battery | Hours a day | mAh a day | Source |
|---|---|---|---|---|
| MLX90640, always on | 20.0 | 24 | 480 | Melexis: 20 mA typical. It stays on because it needs up to 4 min to settle after power-up |
| SPS30, 30 s per cycle | 87.4 | 2.40 | 210 | Sensirion: 55 mA typical at 5 V, through the boost at an assumed 85 % |
| JSN-SR04T, 1 s per cycle | 12.7 | 0.08 | 1 | maker: under 8 mA at 5 V |
| ESP32-S3 awake, 32 s per cycle | 40.0 | 2.56 | 102 | **estimate**: measure on the first build |
| RFM95W at +17 dBm | 87.0 | 0.11 | 9 | SX1276: 87 mA; 1.33 s on air per cycle |
| Feather deep sleep | 0.1 | 24 | 2 | Adafruit: about 100 uA |
| **Total** | | | **805 (3.0 Wh)** | |

The 6600 mAh pack alone lasts about 8 days. A 6 W panel needs under 1 hour of full sun a day at 60 % overall
efficiency, so cloudy weeks in fire season are covered. The camera is most of the budget; outside fire season
a node can switch it off and run for weeks on the battery.

## Radio

915 MHz, 125 kHz bandwidth, spreading factor 7, +17 dBm (50 mW). The longest packet (a 200-byte frame chunk) is
318 ms on air, and a full cycle is 1.33 s every 5 minutes. Spreading factor 7 keeps every packet under 400 ms but
reaches less far than SF9 or SF10; check the link from the actual post before mounting (see the roadmap).

## Setup

```bash
arduino-cli config add board_manager.additional_urls https://espressif.github.io/arduino-esp32/package_esp32_index.json
arduino-cli core install esp32:esp32
arduino-cli lib install "Adafruit MLX90640" "Adafruit MAX1704X" "RadioLib"
arduino-cli compile --upload -p /dev/cu.usbmodem1101 --fqbn esp32:esp32:adafruit_feather_esp32s3 firmware/node
pip install "lentus-eye[gateway] @ git+https://github.com/battlettt/lentus-eye"
lentus gateway --serial /dev/cu.usbmodem1201 --config nodes.json
```

Set `NODE_ID` in `firmware/node/node.ino` to a different number for every node first. Test the camera with a cup
of hot water and the particle sensor with a puff of flour dust tapped near its inlet. Never test with real fire.
