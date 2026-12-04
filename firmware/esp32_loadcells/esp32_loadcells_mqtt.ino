/*
 * Sortyx 2.0 — ESP32 HX711 Load Cell Bridge (MQTT publisher)
 *
 * Variant of esp32_loadcells.ino: keeps the same UART stream to the Pi
 * (W,<bin>,<raw>,<weight>,<signal_ok>) AND additionally publishes the same
 * telemetry as JSON over WiFi/MQTT so the backend MQTT ingestion service can
 * sync it to Supabase + the live dashboard without a physical UART link.
 *
 * MQTT topics (must match backend MQTT_TOPIC_PREFIX, default "sortyx"):
 *
 *     sortyx/<device_id>/data     — bin telemetry payload, e.g.
 *         {"device_id":"sortyx-bin-01","bins":{
 *             "1":{"weight_g":148.2,"raw_counts":42356},
 *             "2":{"weight_g":52.0,"raw_counts":8810},
 *             "3":{"weight_g":12.4,"raw_counts":3310}}}
 *     sortyx/<device_id>/status   — heartbeat, e.g.
 *         {"status":"online","timestamp":"2026-12-03T09:30:00Z","wifi_rssi":-58}
 *
 * The backend accepts bin keys "1"/"2"/"3" (also "glass_metal", "recyclable",
 * "non_recyclable"). Bin numbers map: 1 → glass_metal, 2 → recyclable,
 * 3 → non_recyclable.
 *
 * Configure in firmware/esp32_loadcells/secrets.h (create it, git-ignored):
 *
 *     #define WIFI_SSID       "your-ssid"
 *     #define WIFI_PASSWORD   "your-pass"
 *     #define MQTT_BROKER     "192.168.1.10"   // Pi running the backend broker
 *     #define MQTT_PORT       1883
 *     #define MQTT_USER       ""               // empty when no auth
 *     #define MQTT_PASSWORD   ""
 *     #define MQTT_DEVICE_ID  "sortyx-bin-01"
 *     #define MQTT_TOPIC_PREFIX "sortyx"
 *
 * Required Arduino libraries: PubSubClient, HX711 (and WiFi built in).
 * Enable on the Pi backend/.env:
 *     MQTT_ENABLED=true
 *     MQTT_BROKER_HOST=<this broker>
 *     MQTT_BROKER_PORT=1883
 */

#include <WiFi.h>
#include <PubSubClient.h>
#include <HX711.h>
#include "secrets.h"   // WIFI_SSID, MQTT_BROKER, MQTT_DEVICE_ID, ... (see header)

// ---- HX711 pin map (matches backend/.env HX711_DT_*/HX711_SCK_*) ----------
#define DT_1  32
#define SCK_1 33
#define DT_2  25
#define SCK_2 26
#define DT_3  27
#define SCK_3 14

// Bin 4 has no load cell in .env; keep -1 to disable.
#define DT_4  -1
#define SCK_4 -1

// ---- Optional per-bin calibration on the ESP32 ---------------------------
float TARE_1 = 0.0, SCALE_1 = 0.0;
float TARE_2 = 0.0, SCALE_2 = 0.0;
float TARE_3 = 0.0, SCALE_3 = 0.0;
float TARE_4 = 0.0, SCALE_4 = 0.0;

// ---- Cadence --------------------------------------------------------------
const uint32_t STREAM_INTERVAL_MS   = 200;   // UART line rate per bin (5 Hz)
const uint32_t MQTT_PUBLISH_MS      = 5000;  // aggregate MQTT publish rate
const uint32_t MQTT_STATUS_MS       = 30000; // heartbeat rate
const uint8_t  SAMPLES_PER_READ     = 3;

HX711 cell1, cell2, cell3, cell4;

struct BinCell {
  HX711 *cell;
  int8_t bin_number;
  float  tare;
  float  scale;
  float  last_weight;      // last valid gram reading (for MQTT snapshot)
  long   last_raw;
  bool   alive;
  bool   calibrated;
  uint32_t last_sent;
};

BinCell bins[] = {
  { &cell1, 1, 0, 0, 0, 0, false, false, 0 },
  { &cell2, 2, 0, 0, 0, 0, false, false, 0 },
  { &cell3, 3, 0, 0, 0, 0, false, false, 0 },
  { &cell4, 4, 0, 0, 0, 0, false, false, 0 },
};

WiFiClient wifiClient;
PubSubClient mqtt(wifiClient);

uint32_t last_mqtt_publish = 0;
uint32_t last_mqtt_status  = 0;

// ----------------------------------------------------------------------------
// WiFi / MQTT plumbing
// ----------------------------------------------------------------------------

void ensure_wifi() {
  if (WiFi.status() == WL_CONNECTED) return;
  Serial.print("WiFi connecting");
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  uint32_t started = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - started < 15000) {
    delay(400);
    Serial.print('.');
  }
  Serial.println(WiFi.status() == WL_CONNECTED ? " connected" : " FAILED");
}

void mqtt_connect() {
  if (mqtt.connected()) return;
  String clientId = String(MQTT_DEVICE_ID) + "-esp32";
  bool ok;
  if (MQTT_USER[0] != '\0') {
    ok = mqtt.connect(clientId.c_str(), MQTT_USER, MQTT_PASSWORD);
  } else {
    ok = mqtt.connect(clientId.c_str());
  }
  if (ok) {
    Serial.println("MQTT connected to " MQTT_BROKER);
  } else {
    Serial.printf("MQTT connect failed rc=%d\n", mqtt.state());
  }
}

void publish_status() {
  char ts[24];
  snprintf(ts, sizeof(ts), "%lu", (unsigned long)(millis() / 1000));
  char payload[192];
  snprintf(payload, sizeof(payload),
           "{\"status\":\"online\",\"uptime_s\":%s,\"wifi_rssi\":%d,\"ip\":\"%s\"}",
           ts, WiFi.RSSI(), WiFi.localIP().toString().c_str());
  String topic = String(MQTT_TOPIC_PREFIX) + "/" + MQTT_DEVICE_ID + "/status";
  mqtt.publish(topic.c_str(), payload, false);
}

void publish_bins() {
  // {"device_id":"...","bins":{"1":{"weight_g":..,"raw_counts":..},...}}
  String json = "{\"device_id\":\"" MQTT_DEVICE_ID "\",\"bins\":{";
  bool first = true;
  for (auto &b : bins) {
    if (b.bin_number == 4 && DT_4 < 0) continue;
    if (!b.alive) continue;   // skip flatlined / missing cells
    if (!first) json += ",";
    first = false;
    json += "\"" + String(b.bin_number) + "\":{";
    json += "\"raw_counts\":" + String(b.last_raw);
    if (b.calibrated) {
      json += ",\"weight_g\":" + String(b.last_weight, 1);
    }
    json += "}";
  }
  json += "}}";
  if (first) return;  // no live cells → nothing to publish
  String topic = String(MQTT_TOPIC_PREFIX) + "/" + MQTT_DEVICE_ID + "/data";
  mqtt.publish(topic.c_str(), json.c_str(), false);
  Serial.println("MQTT >> " + topic + " " + json);
}

// ----------------------------------------------------------------------------
// Load cell helpers (identical protocol to esp32_loadcells.ino)
// ----------------------------------------------------------------------------

float read_weight_g(BinCell &b) {
  if (!b.cell->is_ready()) return NAN;
  long raw = b.cell->read_average(SAMPLES_PER_READ);
  if (b.scale != 0.0) {
    return (raw - b.tare) / b.scale;
  }
  return NAN;  // uncalibrated → stream raw counts only
}

bool cell_alive(BinCell &b) {
  if (!b.cell->is_ready()) return false;
  long raw = b.cell->read();
  // Reject rail values: 0, -1 (0xFFFFFF), 8388607 (0x7FFFFF)
  return raw != 0 && raw != -1 && raw != 8388607;
}

void setup() {
  Serial.begin(115200);            // USB serial monitor (debug)
  Serial2.begin(115200, SERIAL_8N1, /*RX=*/16, /*TX=*/17);  // → Pi UART

  if (DT_1 >= 0) cell1.begin(DT_1, SCK_1);
  if (DT_2 >= 0) cell2.begin(DT_2, SCK_2);
  if (DT_3 >= 0) cell3.begin(DT_3, SCK_3);
  if (DT_4 >= 0) cell4.begin(DT_4, SCK_4);

  ensure_wifi();
  mqtt.setServer(MQTT_BROKER, MQTT_PORT);
  mqtt.setBufferSize(1024);
  mqtt_connect();
  if (mqtt.connected()) publish_status();

  Serial.println("ESP32 Sortyx load cell bridge (MQTT) ready.");
}

void loop() {
  ensure_wifi();
  if (!mqtt.connected()) mqtt_connect();
  mqtt.loop();

  uint32_t now = millis();
  for (auto &b : bins) {
    if (DT_4 < 0 && b.bin_number == 4) continue;  // bin 4 disabled
    if (now - b.last_sent < STREAM_INTERVAL_MS) continue;
    b.last_sent = now;

    float w = read_weight_g(b);
    bool alive = cell_alive(b);
    long raw = b.cell->read_average(SAMPLES_PER_READ);
    b.alive = alive;
    b.last_raw = raw;
    if (!isnan(w)) {
      b.last_weight = w;
      b.calibrated = true;
    }

    // UART line: W,<bin>,<raw>,<weight>,<signal_ok>
    Serial2.print("W,");
    Serial2.print(b.bin_number);
    Serial2.print(",");
    Serial2.print(raw);
    Serial2.print(",");
    if (isnan(w)) {
      Serial2.print("");  // empty → Pi treats as uncalibrated
    } else {
      Serial2.print(w, 1);
    }
    Serial2.print(",");
    Serial2.println(alive ? 1 : 0);

    // Mirror to USB debug monitor
    Serial.printf("bin=%d raw=%ld weight=%s ok=%d\n",
                  b.bin_number, raw, isnan(w) ? "-" : String(w, 1).c_str(), alive);
  }

  // Aggregated MQTT publishing
  if (mqtt.connected()) {
    if (now - last_mqtt_publish >= MQTT_PUBLISH_MS) {
      last_mqtt_publish = now;
      publish_bins();
    }
    if (now - last_mqtt_status >= MQTT_STATUS_MS) {
      last_mqtt_status = now;
      publish_status();
    }
  }
}
