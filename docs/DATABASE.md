# Sortyx 2.0 — Database Schema

## Overview

Sortyx uses Supabase (PostgreSQL) as its cloud data store for kiosk metadata, bin state, waste classification/sorting events, and periodic sensor readings. The backend connects with the Supabase service-role/secret key and is responsible for all reads/writes.

- **RLS:** enabled on application tables (migrations also revoke anon/authenticated access in the kiosk schema migration)
- **Access model:** backend-only via `SUPABASE_SECRET_KEY`
- **Timestamps:** stored as `timestamptz` (UTC). Daily dashboard stats are calculated in IST (`Asia/Kolkata`) by backend logic.
- **Current domain model:** three-bin categories `glass_metal`, `recyclable`, `non_recyclable`

## Migrations

| Migration | Purpose |
|-----------|---------|
| [`supabase/migrations/20261110130000_waste_events_schema.sql`](../supabase/migrations/20261110130000_waste_events_schema.sql) | Base kiosk schema (`organizations`, `kiosks`, `bins`, `waste_events`, `sensor_readings`) and supporting indexes/triggers |
| [`supabase/migrations/20261121000000_rename_bins_to_three_bin_model.sql`](../supabase/migrations/20261121000000_rename_bins_to_three_bin_model.sql) | Migrates bins/events to canonical three-bin categories and normalizes historical classifications |
| [`supabase/migrations/20261110140000_drop_unused_schemas.sql`](../supabase/migrations/20261110140000_drop_unused_schemas.sql) | Drops unused legacy schemas (`sortyx`, `sortyx_auth`) if present |

> Note: an earlier `20261110120000_kiosk_schema.sql` migration may exist in project history in some environments; the files above represent the migrations currently tracked in this repository.

## How Data Flows

| When | Backend behavior |
|------|------------------|
| Startup | Resolves the kiosk by `DEVICE_CODE` (`kiosks.device_code`) and caches bin IDs/mappings |
| AI classification received | Inserts a `waste_events` row with AI response fields and kiosk decision metadata |
| Before lid opens | Reads current bin weight (if available/calibrated) for `weight_before_g` |
| During sorting | Updates `waste_events.sorting_status` (for example bin opening / awaiting deposit / deposit confirmed / failed) |
| After lid closes and settles | Records post-deposit weight, computes/stores weight fields as available, and marks event completed when applicable |
| Periodic telemetry | Updates kiosk heartbeat (`last_seen_at`) and records `sensor_readings` / latest bin sensor snapshots |
| Offline/network failure | Queues unsent events in memory and flushes idempotently when connectivity returns |

## Tables

### `organizations`
- `id` (UUID, PK)
- `name`, `slug`
- `created_at`, `updated_at`

### `kiosks`
Represents one physical Sortyx station.

- `id` (UUID, PK)
- `organization_id` (FK -> `organizations.id`)
- `device_code` (unique; must match backend `DEVICE_CODE`)
- `display_name`
- `status` (for example `active`, `inactive`, `maintenance`)
- `last_seen_at` (heartbeat)
- `created_at`, `updated_at`

### `bins`
Three physical bins per kiosk.

- `id` (UUID, PK)
- `kiosk_id` (FK -> `kiosks.id`)
- `bin_number` (`1..3`)
- `category` (`glass_metal`, `recyclable`, `non_recyclable`)
- `display_name` (for example `Glass/Metal`, `Recyclable`, `Non-Recyclable`)
- `latest_distance_cm`, `latest_fill_percentage`, `latest_weight_g`
- `sensor_status`
- `last_reading_at`
- `created_at`, `updated_at`

### `waste_events`
One row per classified item/event processed by the kiosk.

**AI/classification fields (as returned/recorded):**
- `item_name`
- `classification` (raw AI label from Cloud Run response)
- `confidence`
- `bin_color`
- `explanation`
- `ai_provider` (model/provider identifier reported by Cloud Run response)
- `ai_timestamp`
- `processing_time_s`

**Kiosk decision and sorting fields:**
- `category` (`glass_metal`, `recyclable`, `non_recyclable`, or null when not sorted)
- `material` (finer label when available)
- `is_hazardous`
- `classification_status` (for example `classified`, `rejected`, `manual_review`, `hazardous`)
- `sorting_status` (physical workflow state such as `bin_opening`, `awaiting_deposit`, `deposit_confirmed`, `completed`, `failed`)
- `decision_reason`
- `bin_id` (target bin, nullable)
- `kiosk_id`

**Weight fields (only when load-cell readings are available/calibrated):**
- `weight_before_g`
- `weight_after_g`
- `weight_g` (deposited weight; generated/stored per schema logic where applicable)

**Timestamps:**
- `created_at`, `updated_at`, `completed_at`

### `sensor_readings`
Periodic per-bin telemetry/history.

- `id` (UUID, PK)
- `bin_id` (FK -> `bins.id`)
- `distance_cm` (nullable)
- `fill_percentage` (nullable)
- `weight_g` (nullable)
- `sensor_status` (for example `online`, `offline`, `error`, `not_configured`, `uncalibrated`, `simulation`)
- `recorded_at`

A reading is typically recorded only when at least one meaningful measurement is available.

## Data Integrity Notes

1. Waste images are processed in memory for classification and are not stored in the database.
2. Unconfigured/unavailable sensors should not produce invented readings; null/appropriate status values are used.
3. Daily statistics are based on completed sorting events.
4. All stored timestamps are UTC; reporting windows may be computed in IST.
5. Event identifiers are generated in a way that supports idempotent retries when offline events are flushed.

## Example Queries

### Completed items and total deposited weight today (IST) by bin

```sql
select b.display_name,
       b.category,
       count(*) as items,
       round(coalesce(sum(e.weight_g), 0) / 1000.0, 3) as kg
from waste_events e
join bins b on b.id = e.bin_id
where e.sorting_status = 'completed'
  and e.created_at >= (now() at time zone 'Asia/Kolkata')::date at time zone 'Asia/Kolkata'
group by b.display_name, b.category
order by b.category;
```

### Events where AI label and final kiosk category differ

```sql
select item_name,
       classification,
       category,
       confidence,
       explanation,
       created_at
from waste_events
where category is not null
  and classification is not null
  and lower(regexp_replace(classification, '[- ]', '_', 'g')) <> category
order by created_at desc;
```

### Latest sensor snapshot per bin

```sql
select b.display_name,
       b.category,
       b.latest_distance_cm,
       b.latest_fill_percentage,
       b.latest_weight_g,
       b.sensor_status,
       b.last_reading_at
from bins b
order by b.bin_number;
```
