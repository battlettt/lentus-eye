// Lentus Eye node: Adafruit ESP32-S3 Feather (4 MB flash, 2 MB PSRAM), Arduino-ESP32 core 3.x.
// Libraries: Adafruit MLX90640, Adafruit MAX1704X, RadioLib.
//
// Every 5 minutes: read the thermal camera, the particle sensor and the ultrasonic sensor, send one REPORT and
// four FRAME packets over LoRa (format in lentus/lora.py), then deep-sleep. The camera stays powered through
// sleep (its datasheet asks up to 4 minutes to settle after power-up); everything on the 5 V rail is cut.
//
// Wiring (see docs/HARDWARE.md):
//   MLX90640      STEMMA QT port (SDA GPIO3, SCL GPIO4, powered by I2C_POWER GPIO7), 400 kHz
//   SPS30         own bus: SDA GPIO5, SCL GPIO6, 100 kHz (its maximum); 10 kOhm pull-ups fed from GPIO9
//                 so they are dead when the sensor is off; SEL tied to GND (I2C); VDD from the 5 V boost
//   JSN-SR04T     TRIG GPIO11; ECHO through 10 kOhm (top) / 20 kOhm (bottom) to GPIO12; VCC from the 5 V boost
//   5 V boost     TPS61023 MiniBoost, EN on GPIO10
//   RFM95W        SCK 36, MOSI 35, MISO 37, CS GPIO8 (A5), RST GPIO14 (A4), G0/DIO0 GPIO15 (A3)
#include <Wire.h>
#include <SPI.h>
#include <RadioLib.h>
#include <Adafruit_MLX90640.h>
#include <Adafruit_MAX1704X.h>
#include "driver/gpio.h"
#include "esp_sleep.h"

#define NODE_ID      1          // set a different number on every node
#define PIN_I2C_PWR  7
#define PIN_SPS_SDA  5
#define PIN_SPS_SCL  6
#define PIN_PU_EN    9
#define PIN_BOOST_EN 10
#define PIN_TRIG     11
#define PIN_ECHO     12
#define LORA_CS      8
#define LORA_RST     14
#define LORA_DIO0    15
#define PERIOD_S     300
#define SPS_WARMUP_MS 30000     // SPS30 start-up time at 50 to 100 particles/cm3 (datasheet)
#define CLEAN_EVERY  2016       // cycles = 7 days; power-off resets the sensor's own cleaning timer
#define LOW_BATT_MV  3450

enum { F_SPS30 = 1, F_MLX = 2, F_JSN = 4, F_CLEANED = 8, F_LOWBATT = 16 };

RTC_DATA_ATTR uint16_t seq = 0;
RTC_DATA_ATTR uint32_t cyclesSinceClean = CLEAN_EVERY;   // clean on the first cycle

TwoWire spsWire = TwoWire(1);
Adafruit_MLX90640 mlx;
Adafruit_MAX17048 gauge;
SX1276 radio = new Module(LORA_CS, LORA_DIO0, LORA_RST, RADIOLIB_NC);
static float frame[768];

// ------------------------------------------------------------------ CRCs --
static uint16_t crc16(const uint8_t *d, size_t n) {           // CRC-16/CCITT, poly 0x1021, init 0xFFFF
  uint16_t c = 0xFFFF;
  while (n--) {
    c ^= (uint16_t)(*d++) << 8;
    for (int i = 0; i < 8; i++) c = (c & 0x8000) ? (c << 1) ^ 0x1021 : c << 1;
  }
  return c;
}

static uint8_t crc8(const uint8_t *d, size_t n) {             // Sensirion: poly 0x31, init 0xFF
  uint8_t c = 0xFF;
  while (n--) {
    c ^= *d++;
    for (int i = 0; i < 8; i++) c = (c & 0x80) ? (c << 1) ^ 0x31 : c << 1;
  }
  return c;
}

// ----------------------------------------------------------------- SPS30 --
static bool spsCmd(uint16_t ptr, const uint8_t *arg = nullptr, size_t n = 0) {
  spsWire.beginTransmission(0x69);
  spsWire.write(ptr >> 8);
  spsWire.write(ptr & 0xFF);
  for (size_t i = 0; i < n; i++) spsWire.write(arg[i]);
  return spsWire.endTransmission() == 0;
}

static bool spsRead(uint16_t ptr, uint16_t *words, size_t nwords) {
  if (!spsCmd(ptr)) return false;
  delay(5);
  if (spsWire.requestFrom(0x69, (int)(nwords * 3)) != (int)(nwords * 3)) return false;
  for (size_t i = 0; i < nwords; i++) {
    uint8_t b[3] = {(uint8_t)spsWire.read(), (uint8_t)spsWire.read(), (uint8_t)spsWire.read()};
    if (crc8(b, 2) != b[2]) return false;
    words[i] = (b[0] << 8) | b[1];
  }
  return true;
}

static void powerOn5V(bool on) {
  digitalWrite(PIN_BOOST_EN, on);
  digitalWrite(PIN_PU_EN, on);       // pull-ups live only while the sensor is powered
}

static bool spsStart() {
  spsWire.begin(PIN_SPS_SDA, PIN_SPS_SCL, 100000);
  delay(100);
  uint8_t arg[3] = {0x05, 0x00, 0};  // 0x05: big-endian unsigned 16-bit integers (firmware 2.0 and later)
  arg[2] = crc8(arg, 2);
  return spsCmd(0x0010, arg, 3);
}

// ------------------------------------------------------------- JSN-SR04T --
static uint16_t jsnDistanceMm(float airC) {
  uint32_t mm[5];
  int n = 0;
  float c = 331.3f + 0.606f * airC;                       // speed of sound, m/s
  for (int i = 0; i < 5; i++) {
    digitalWrite(PIN_TRIG, HIGH);
    delayMicroseconds(20);                                // 20 us: shorter pulses give bad readings on V3.0
    digitalWrite(PIN_TRIG, LOW);
    uint32_t us = pulseIn(PIN_ECHO, HIGH, 40000);
    if (us) mm[n++] = (uint32_t)(us * c / 2000.0f);
    delay(70);
  }
  if (n < 3) return 0xFFFF;
  for (int i = 1; i < n; i++)
    for (int j = i; j > 0 && mm[j] < mm[j - 1]; j--) { uint32_t t = mm[j]; mm[j] = mm[j - 1]; mm[j - 1] = t; }
  return (uint16_t)min<uint32_t>(mm[n / 2], 0xFFFE);
}

// ----------------------------------------------------------------- LoRa --
struct Buf {
  uint8_t b[200];
  size_t n = 0;
  void u8(uint8_t v) { b[n++] = v; }
  void u16(uint16_t v) { u8(v & 0xFF); u8(v >> 8); }
  void u32(uint32_t v) { u16(v & 0xFFFF); u16(v >> 16); }
  void seal() { u16(crc16(b, n)); }
};

static uint16_t scaled(float v, float s) { return isnan(v) ? 0xFFFF : (uint16_t)constrain(lroundf(v * s), 0, 0xFFFE); }
static int16_t centi(float v) { return isnan(v) ? -32768 : (int16_t)constrain(lroundf(v * 100), -32767, 32767); }

// RadioLib 8 takes a config struct: 915 MHz, SF7, BW 125 kHz, CR 4/5, +17 dBm, 8-symbol preamble
static ConfigLoRa_t loraConfig() {
  ConfigLoRa_t c;
  c.frequency = RADIOLIB_UNIT_MEGA(915);
  c.bandwidth = RADIOLIB_UNIT_KILO(125);
  c.spreadingFactor = 7;
  c.codingRate = 5;
  c.syncWord = RADIOLIB_LORA_SYNC_WORD_PRIVATE;
  c.power = 17;
  c.preambleLength = 8;
  return c;
}

void setup() {
  uint32_t t0 = millis();
  gpio_hold_dis((gpio_num_t)PIN_I2C_PWR);
  gpio_hold_dis((gpio_num_t)PIN_BOOST_EN);
  pinMode(PIN_I2C_PWR, OUTPUT); digitalWrite(PIN_I2C_PWR, HIGH);
  pinMode(PIN_BOOST_EN, OUTPUT); pinMode(PIN_PU_EN, OUTPUT); powerOn5V(false);
  pinMode(PIN_TRIG, OUTPUT); digitalWrite(PIN_TRIG, LOW);
  pinMode(PIN_ECHO, INPUT);
  Serial.begin(115200);

  Wire.begin();                               // SDA 3, SCL 4
  Wire.setClock(400000);                      // the camera's EEPROM may only be read at 400 kHz or less
  uint16_t mv = gauge.begin(&Wire) ? (uint16_t)(gauge.cellVoltage() * 1000) : 0;
  uint8_t flags = 0;
  bool low = mv && mv < LOW_BATT_MV;
  if (low) flags |= F_LOWBATT;

  // particles: start the fan first, it needs the longest
  bool sps = false;
  if (!low) {
    powerOn5V(true);
    sps = spsStart();
  }

  // thermal frame
  float tAir = NAN, tMax = NAN;
  if (mlx.begin(MLX90640_I2CADDR_DEFAULT, &Wire)) {
    mlx.setMode(MLX90640_CHESS);
    mlx.setResolution(MLX90640_ADC_18BIT);
    mlx.setRefreshRate(MLX90640_2_HZ);
    if (mlx.getFrame(frame) == 0) {
      flags |= F_MLX;
      tAir = mlx.getTa(false) - OPENAIR_TA_SHIFT;
      tMax = -1000;
      for (int i = 0; i < 768; i++) tMax = max(tMax, frame[i]);
    }
  }

  // water distance (5 V rail is on when the battery allows; the sensor has no other supply)
  uint16_t dist = 0xFFFF;
  if (!low) {
    dist = jsnDistanceMm(isnan(tAir) ? 15.0f : tAir);
    if (dist != 0xFFFF) flags |= F_JSN;
  }

  // particles: wait out the start-up time, read, maybe clean, stop
  uint16_t pm[10] = {0};
  if (sps) {
    while (millis() - t0 < SPS_WARMUP_MS) delay(200);
    uint16_t ready = 0;
    for (int i = 0; i < 20 && !(spsRead(0x0202, &ready, 1) && (ready & 1)); i++) delay(250);
    if (ready & 1 && spsRead(0x0300, pm, 10)) flags |= F_SPS30;
    if (++cyclesSinceClean >= CLEAN_EVERY) {
      spsCmd(0x5607);                          // fan at full speed for 10 s, only works while measuring
      delay(11000);
      cyclesSinceClean = 0;
      flags |= F_CLEANED;
    }
    spsCmd(0x0104);
  }
  powerOn5V(false);

  Serial.printf("node %d seq %u batt %u mV flags %u pm2.5 %d ug/m3 dist %u mm air %.1f C hottest %.1f C\n",
                NODE_ID, seq, mv, flags, (flags & F_SPS30) ? pm[1] : -1, dist, tAir, tMax);

  // radio
  SPI.begin();
  if (radio.begin(loraConfig()) == RADIOLIB_ERR_NONE) {
    Buf r;
    r.u8(1); r.u16(NODE_ID); r.u16(seq); r.u32(millis() / 1000 + (uint32_t)seq * PERIOD_S);   // relative clock
    r.u16(mv); r.u8(flags);
    // uint16 format gives whole ug/m3: PM1.0, PM2.5, PM4, PM10 are words 0..3
    bool ok = flags & F_SPS30;
    r.u16(ok ? pm[0] * 10 : 0xFFFF); r.u16(ok ? pm[1] * 10 : 0xFFFF); r.u16(ok ? pm[3] * 10 : 0xFFFF);
    r.u16(dist);
    r.u16((uint16_t)centi(tAir)); r.u16((uint16_t)centi(tMax));
    r.seal();
    radio.transmit(r.b, r.n);
    if (flags & F_MLX) {
      for (int k = 0; k < 4; k++) {
        Buf f;
        f.u8(2); f.u16(NODE_ID); f.u16(seq); f.u8(k);
        for (int i = k * 192; i < (k + 1) * 192; i++) {
          float v = frame[i];
          f.u8(isnan(v) ? 255 : (uint8_t)constrain(lroundf((v + 20) * 2), 0, 254));
        }
        f.seal();
        radio.transmit(f.b, f.n);
      }
    }
    radio.sleep();
  }
  seq++;

  // sleep until the next 5-minute mark; keep the camera powered and the boost off through sleep
  digitalWrite(PIN_I2C_PWR, HIGH);
  gpio_hold_en((gpio_num_t)PIN_I2C_PWR);
  gpio_hold_en((gpio_num_t)PIN_BOOST_EN);
  gpio_deep_sleep_hold_en();
  uint32_t spent = millis() - t0;
  esp_sleep_enable_timer_wakeup((uint64_t)(PERIOD_S * 1000 - min<uint32_t>(spent, PERIOD_S * 1000 - 1000)) * 1000ULL);
  esp_deep_sleep_start();
}

void loop() {}
