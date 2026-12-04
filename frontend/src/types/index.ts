/* ── Sortyx 2.0 — Shared TypeScript Types ────────────────────────── */

export enum SystemState {
  Idle = 'idle',
  PersonDetected = 'person_detected',
  CameraActive = 'camera_active',
  ImageCapture = 'image_capture',
  Classifying = 'classifying',
  ClassificationResult = 'classification_result',
  ServoOpening = 'servo_opening',
  AwaitingDeposit = 'awaiting_deposit',
  LidClosing = 'lid_closing',
  Error = 'error',
  ManualReview = 'manual_review',
}

/** Centralized kiosk UI workflow phase mapped from backend states + audio/idle rules. */
export type UIWorkflowPhase =
  | 'IDLE'
  | 'APPROACH_DETECTED'
  | 'ACTIVE'
  | 'WASTE_DETECTED'
  | 'CLASSIFYING'
  | 'BIN_OPENING'
  | 'AWAITING_DEPOSIT'
  | 'DEPOSIT_CONFIRMED'
  | 'BIN_CLOSING'
  | 'COMPLETED'
  | 'MANUAL_REVIEW'
  | 'ERROR'
  | 'RETURNING_TO_IDLE';

export type WasteCategory =
  | 'glass_metal'
  | 'recyclable'
  | 'non_recyclable';

export type SensorHealthStatus =
  | 'ok'
  | 'error'
  | 'not_configured'
  | 'online'
  | 'offline'
  | 'simulation'
  | 'uncalibrated';

export type DepositVerificationStatus =
  | 'pending'
  | 'confirmed'
  | 'unconfirmed'
  | 'unavailable';

export type SystemHealthLevel = 'online' | 'degraded' | 'offline';

export interface BinStatus {
  id: string;
  binNumber: 1 | 2 | 3;
  category: WasteCategory;
  displayName: string;
  title: string;
  /* Ultrasonic fill telemetry (independent from weight) */
  fillPercentage: number | null;
  fillAvailable: boolean;
  fillUpdatedAt: string | null;
  fillReceivedAtMs: number | null;
  fillWarningPct: number;
  fillCriticalPct: number;
  sensorStatus: SensorHealthStatus;
  distanceCm: number | null;
  emptyDistanceCm: number | null;
  fullDistanceCm: number | null;
  /* Load-cell weight telemetry (independent from fill) */
  weightKg: number | null;
  weightG: number | null;
  weightPercentage: number | null;
  maxWeightG: number | null;
  weightCapacityConfigured: boolean;
  weightWarningPct: number;
  weightCriticalPct: number;
  weightUpdatedAt: string | null;
  weightReceivedAtMs: number | null;
  weightDisplay: string;
  isCalibrated: boolean;
  loadCellConnected: boolean;
  loadCellStatus: string;
  rawCounts: number | null;
  signalOk: boolean;
  weightStatus: string;
  tareOffset: number | null;
  scaleFactor: number | null;
}

export interface ClassificationResult {
  wasteName: string;
  category?: WasteCategory | null;
  confidence: number;
  reason: string;
  isHazardous: boolean;
  requiresManualReview: boolean;
  imageUrl?: string;
  binId?: string;
}

export interface SortingProgress {
  objectDetected: boolean;
  classified: boolean;
  binOpening: boolean;
  waitingForDeposit: boolean;
  closingBin: boolean;
  targetBin: WasteCategory | null;
  depositStatus: DepositVerificationStatus;
  cycleClosed: boolean;
}

export interface DailyStats {
  totalItems: number;
  glassMetal: number;
  recyclable: number;
  nonRecyclable: number;
  loading: boolean;
  available: boolean;
  lastUpdatedIstDate: string | null;
  lastFetchedAtMs: number | null;
}

export interface WSMessage {
  type: string;
  payload?: Record<string, unknown>;
  timestamp?: string;
  [key: string]: unknown;
}

export interface SystemStatus {
  state: SystemState;
  isOnline: boolean;
  backendReachable: boolean;
  simulationMode: boolean;
  cameraAvailable: boolean;
  servoConnected: boolean;
  sensorStatuses: Record<string, string>;
  version?: string;
  /* MQTT device heartbeat (optional) */
  mqttDeviceId?: string;
  mqttStatus?: string;
  mqttLastSeenAt?: string;
}

/** Response shape of GET /api/mqtt/status. */
export interface MqttIngestStatus {
  enabled: boolean;
  started: boolean;
  broker?: string | null;
  topic_prefix?: string | null;
  message_count?: number;
  last_device_id?: string | null;
  last_message_at?: string | null;
  message?: string;
}

export interface QuotaStatus {
  quotaExceeded: boolean;
  message: string;
  retryAfterSeconds: number;
}
