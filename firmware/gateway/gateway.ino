// Lentus Eye gateway: any ESP32-S3 board with an RFM95W, Arduino-ESP32 core 3.x, RadioLib.
// Listens on 915 MHz with the nodes' settings and prints every packet as  RX,<rssi>,<hex>  on USB serial.
// `lentus gateway --serial <port> --config nodes.json` on the laptop or Pi decodes them and raises alerts.
// Receive only. Same pins as the node: CS GPIO8, RST GPIO14, G0/DIO0 GPIO15, default SPI.
#include <SPI.h>
#include <RadioLib.h>

SX1276 radio = new Module(8, 15, 14, RADIOLIB_NC);
volatile bool got = false;
void ICACHE_RAM_ATTR onPacket() { got = true; }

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
  Serial.begin(115200);
  SPI.begin();
  int st = radio.begin(loraConfig());
  Serial.printf("boot radio=%d\n", st);
  radio.setIrqAction(onPacket);
  radio.startReceive();
}

void loop() {
  if (!got) return;
  got = false;
  uint8_t buf[256];
  size_t n = radio.getPacketLength();
  if (n > sizeof(buf)) n = sizeof(buf);
  if (radio.readData(buf, n) == RADIOLIB_ERR_NONE) {
    Serial.printf("RX,%d,", (int)radio.getRSSI());
    for (size_t i = 0; i < n; i++) Serial.printf("%02x", buf[i]);
    Serial.println();
  }
  radio.startReceive();
}
