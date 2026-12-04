-- Sortyx 2.0 — ESP32 UART load-cell persistence columns.
--
-- The ESP32 now streams HX711 readings over UART to the Pi; the backend
-- parses them and writes them here:
--   1. sensor_readings  — one row per accepted reading, including the raw
--                         24-bit HX711 ADC counts from the ESP32.
--   2. bins             — latest per-bin snapshot columns for the dashboard.
--
-- Safe to re-run: every statement is guarded.

-- 1. sensor_readings.raw_counts (HX711 ADC counts, may be negative)
ALTER TABLE sensor_readings
  ADD COLUMN IF NOT EXISTS raw_counts BIGINT;

-- 2. bins snapshot columns
ALTER TABLE bins
  ADD COLUMN IF NOT EXISTS latest_raw_counts BIGINT,
  ADD COLUMN IF NOT EXISTS latest_load_cell_status TEXT;

-- 3. Helpful index for recent readings per bin (dashboard charts)
CREATE INDEX IF NOT EXISTS sensor_readings_bin_recorded_idx
  ON sensor_readings (bin_id, recorded_at DESC);
