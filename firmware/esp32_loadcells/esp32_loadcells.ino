/*
 * Sortyx 2.0 — ESP32 HX711 Load Cell UART Bridge
 *
 * Reads the four HX711 load cells (bins 1-4) and streams every reading over
 * UART (Serial2 TX → Raspberry Pi RX) at 115200 baud, 8N1.
 *
 * Line protocol (one line per update, newline-terminated):
 *
 *     W,<bin_number>,<raw_counts>,<weight_g>,<signal_ok>
 *
 *     bin_number  : 1..4
 *     raw_counts  : signed 24-bit HX711 ADC count
 *     weight_g    : grams converted with tare/scale on the ESP32
 *                   (leave empty when uncalibrated → Pi shows raw only)
 *     signal_ok   : 1 when the cell is responding, 0 when flatlined
 *
 * Example:  W,1,42356,148.2,1
 *
 * Wiring (ESP32 → Pi):
 *     ESP32 Serial2 TX (GPIO17) → Pi RXD (GPIO15 / /dev/ttyAMA0)
 *     ESP32 GND                 → Pi GND        (common ground required!)
 *     Pi TXD → ESP32 RX is optional (only needed if you send commands).
 *
 * Enable on the Pi backend/.env:
 *     ESP32_UART_ENABLED=true
 *     ESP32_UART_PORT=/dev/ttyAMA0
 *     ESP32_UART_BAUD=115200
 */

#include <HX711.h>

// ---- HX711 pin map (matches backend/.env HX711_DT_*/HX711_SCK_*) ----------
// Wire each HX711 DT/SCK to ESP32 GPIOs instead of Pi GPIOs now.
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
// Leave 0.0 to stream raw counts only (Pi then shows raw_counts and
// "Not Calibrated"). Set these after running the same tare/scale routine
// you used on the Pi, or keep calibration on the Pi by leaving 0.
float TARE_1 = 0.0, SCALE_1 = 0.0;
float TARE_2 = 0.0, SCALE_2 = 0.0;
float TARE_3 = 0.0, SCALE_3 = 0.0;
float TARE_4 = 0.0, SCALE_4 = 0.0;

// ---- Streaming cadence ----------------------------------------------------
const uint32_t STREAM_INTERVAL_MS = 200;   // 5 Hz per bin
const uint8_t  SAMPLES_PER_READ   = 3;     // averaged HX711 samples

HX711 cell1, cell2, cell3, cell4;

struct BinCell {
  HX711 *cell;
  int8_t bin_number;
  float  tare;
  float  scale;
  float  last_weight;
  uint32_t last_sent;
};

BinCell bins[] = {
  { &cell1, 1, 0, 0, 0, 0 },
  { &cell2, 2, 0, 0, 0, 0 },
  { &cell3, 3, 0, 0, 0, 0 },
  { &cell4, 4, 0, 0, 0, 0 },
};

void setup() {
  Serial.begin(115200);            // USB serial monitor (debug)
  Serial2.begin(115200, SERIAL_8N1, /*RX=*/16, /*TX=*/17);  // → Pi UART

  if (DT_1 >= 0) cell1.begin(DT_1, SCK_1);
  if (DT_2 >= 0) cell2.begin(DT_2, SCK_2);
  if (DT_3 >= 0) cell3.begin(DT_3, SCK_3);
  if (DT_4 >= 0) cell4.begin(DT_4, SCK_4);

  Serial.println("ESP32 Sortyx load cell bridge ready.");
}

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

void loop() {
  uint32_t now = millis();
  for (auto &b : bins) {
    if (DT_1 < 0 && b.bin_number == 4) continue;  // bin 4 disabled
    if (now - b.last_sent < STREAM_INTERVAL_MS) continue;
    b.last_sent = now;

    float w = read_weight_g(b);
    bool alive = cell_alive(b);
    long raw = b.cell->read_average(SAMPLES_PER_READ);

    // W,<bin>,<raw>,<weight>,<signal_ok>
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
}
