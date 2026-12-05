import {
  SystemState,
  type BinStatus,
  type ClassificationResult,
  type DailyStats,
  type DepositVerificationStatus,
  type QuotaStatus,
  type SortingProgress,
  type SystemHealthLevel,
  type SystemStatus,
  type UIWorkflowPhase,
  type WasteCategory,
} from './types';
import {
  getBinStatuses,
  getSystemStatus,
  getTodayStats,
  mapRawSystemStatus,
  type RawDailyStatsResponse,
} from './services/api';
import { getIstDateKey } from './time';

export const RETURN_TO_IDLE_DELAY_MS = 5000;
export const SENSOR_STALE_MS = 35000;
const STATUS_POLL_INTERVAL_MS = 10000;

export interface AppState {
  systemState: SystemState;
  uiPhase: UIWorkflowPhase;
  hasInteractedSinceBoot: boolean;
  binStatuses: BinStatus[];
  classificationResult: ClassificationResult | null;
  sortingProgress: SortingProgress;
  dailyStats: DailyStats;
  systemStatus: SystemStatus;
  quotaStatus: QuotaStatus;
  wsConnected: boolean;
  frozenImageUrl: string | null;
  repositionMessage: string | null;
  errorMessage: string | null;
  classificationWarning: string | null;
  depositNotice: string | null;
  sortingSuccess: boolean;
  voiceoverPlaying: boolean;
}

function createDefaultBin(
  binNumber: 1 | 2 | 3,
  category: WasteCategory,
  displayName: string,
  title: string,
): BinStatus {
  return {
    id: category,
    binNumber,
    category,
    displayName,
    title,
    fillPercentage: null,
    fillAvailable: false,
    fillUpdatedAt: null,
    fillReceivedAtMs: null,
    fillWarningPct: 75,
    fillCriticalPct: 90,
    sensorStatus: 'not_configured',
    distanceCm: null,
    emptyDistanceCm: null,
    fullDistanceCm: null,
    weightKg: null,
    weightG: null,
    weightPercentage: null,
    maxWeightG: null,
    weightCapacityConfigured: false,
    weightWarningPct: 75,
    weightCriticalPct: 90,
    weightUpdatedAt: null,
    weightReceivedAtMs: null,
    weightDisplay: 'Not Calibrated',
    isCalibrated: false,
    loadCellConnected: false,
    loadCellStatus: 'Load Cell Disconnected',
    rawCounts: null,
    signalOk: false,
    weightStatus: 'uncalibrated',
    tareOffset: null,
    scaleFactor: null,
  };
}

const defaultBins: BinStatus[] = [
  createDefaultBin(1, 'glass_metal', 'Glass/Metal', 'BIN 1 – GLASS/METAL'),
  createDefaultBin(2, 'recyclable', 'Recyclable', 'BIN 2 – RECYCLABLE'),
  createDefaultBin(3, 'non_recyclable', 'Non-Recyclable', 'BIN 3 – NON-RECYCLABLE'),
];

const defaultProgress: SortingProgress = {
  objectDetected: false,
  classified: false,
  binOpening: false,
  waitingForDeposit: false,
  closingBin: false,
  targetBin: null,
  depositStatus: 'pending',
  cycleClosed: false,
};

const defaultQuota: QuotaStatus = {
  quotaExceeded: false,
  message: '',
  retryAfterSeconds: 0,
};

export function createInitialState(): AppState {
  return {
    systemState: SystemState.Idle,
    uiPhase: 'IDLE',
    hasInteractedSinceBoot: false,
    binStatuses: defaultBins.map((b) => ({ ...b })),
    classificationResult: null,
    sortingProgress: { ...defaultProgress },
    dailyStats: {
      totalItems: 0,
      glassMetal: 0,
      recyclable: 0,
      nonRecyclable: 0,
      loading: true,
      available: false,
      lastUpdatedIstDate: null,
      lastFetchedAtMs: null,
    },
    systemStatus: {
      state: SystemState.Idle,
      isOnline: false,
      backendReachable: false,
      simulationMode: false,
      cameraAvailable: false,
      servoConnected: false,
      sensorStatuses: {},
    },
    quotaStatus: { ...defaultQuota },
    wsConnected: false,
    frozenImageUrl: null,
    repositionMessage: null,
    errorMessage: null,
    classificationWarning: null,
    depositNotice: null,
    sortingSuccess: false,
    voiceoverPlaying: false,
  };
}

export type BinMergePayload = Record<string, unknown> & {
  _source?: 'fill' | 'weight' | 'full';
};

export type AppAction =
  | {
      type: 'BACKEND_STATE_UPDATE';
      payload: {
        state: SystemState;
        targetBin?: WasteCategory | null;
        depositConfirmed?: boolean | null;
        depositStatus?: DepositVerificationStatus;
        errorMessage?: string | null;
        frozenImageUrl?: string | null;
        repositionMessage?: string | null;
      };
    }
  | { type: 'SET_BIN_STATUSES'; payload: BinMergePayload[] }
  | { type: 'UPDATE_BIN'; payload: BinMergePayload }
  | { type: 'SET_CLASSIFICATION'; payload: ClassificationResult | null }
  | { type: 'SET_SORTING_PROGRESS'; payload: Partial<SortingProgress> }
  | { type: 'RESET_SORTING_PROGRESS' }
  | { type: 'SET_DAILY_STATS'; payload: Partial<DailyStats> }
  | { type: 'SET_SYSTEM_STATUS'; payload: Partial<SystemStatus> }
  | { type: 'SET_QUOTA_STATUS'; payload: QuotaStatus }
  | { type: 'SET_WS_CONNECTED'; payload: boolean }
  | { type: 'SET_FROZEN_IMAGE'; payload: string | null }
  | { type: 'SET_REPOSITION_MESSAGE'; payload: string | null }
  | { type: 'SET_DEPOSIT_UNCONFIRMED'; payload: { targetBin?: WasteCategory | null; message?: string } }
  | { type: 'SET_ERROR'; payload: { message: string } }
  | { type: 'TRIGGER_SORTING_SUCCESS' }
  | { type: 'CLEAR_SORTING_SUCCESS' }
  | { type: 'RETURN_TO_IDLE_EXPIRED' }
  | { type: 'FORCE_IDLE_RESET' };

export function normalizeCategory(raw: unknown): WasteCategory | null {
  if (typeof raw !== 'string' || !raw.trim()) return null;
  const v = raw.trim().toLowerCase().replace(/[-\s]+/g, '_');
  if (v === 'glass_metal' || v === 'glassmetal' || v === 'glass' || v === 'metal' || v === 'bin_1') {
    return 'glass_metal';
  }
  if (v === 'recyclable' || v === 'plastic' || v === 'paper' || v === 'bin_2') {
    return 'recyclable';
  }
  if (v === 'non_recyclable' || v === 'nonrecyclable' || v === 'trash' || v === 'general' || v === 'bin_3') {
    return 'non_recyclable';
  }
  return null;
}

function getCanonicalBinNumber(b: Record<string, unknown> | null | undefined): 1 | 2 | 3 {
  if (!b) return 1;
  const cat = String(b.category ?? b.id ?? b.bin ?? b.bin_id ?? '').toLowerCase().replace('-', '_');
  if (cat.includes('non')) return 3;
  if (cat.includes('glass') || cat.includes('metal')) return 1;
  if (cat.includes('recycl')) return 2;
  const num = Number(b.binNumber ?? b.bin_number);
  if (num === 2) return 2;
  if (num === 3) return 3;
  return 1;
}

function toFiniteNumber(val: unknown): number | null {
  if (val === null || val === undefined || val === '') return null;
  const n = Number(val);
  return Number.isFinite(n) ? n : null;
}

/**
 * Independently merges ultrasonic fill telemetry and load-cell weight telemetry.
 * Fill updates NEVER overwrite weight readings, and weight updates NEVER overwrite fill readings.
 */
export function mergeBinData(base: BinStatus, incoming: BinMergePayload, nowMs: number = Date.now()): BinStatus {
  const source = incoming._source;
  const hasFillFields =
    source === 'fill' ||
    source === 'full' ||
    (source !== 'weight' &&
      (incoming.fillPercentage !== undefined ||
        incoming.fill_percentage !== undefined ||
        incoming.fillAvailable !== undefined ||
        incoming.fill_available !== undefined ||
        incoming.sensorStatus !== undefined ||
        incoming.sensor_status !== undefined ||
        incoming.distanceCm !== undefined ||
        incoming.distance_cm !== undefined));

  const hasExplicitWeightValues =
    incoming.weightPercentage !== undefined ||
    incoming.weight_percentage !== undefined ||
    incoming.weightUpdatedAt !== undefined ||
    incoming.weight_updated_at !== undefined ||
    incoming.weightCapacityConfigured !== undefined ||
    incoming.weight_capacity_configured !== undefined ||
    (incoming.isCalibrated !== undefined && incoming.isCalibrated !== null) ||
    (incoming.is_calibrated !== undefined && incoming.is_calibrated !== null) ||
    (incoming.loadCellConnected !== undefined && incoming.loadCellConnected !== null) ||
    (incoming.load_cell_connected !== undefined && incoming.load_cell_connected !== null) ||
    (incoming.weightKg !== undefined && incoming.weightKg !== null) ||
    (incoming.weight_kg !== undefined && incoming.weight_kg !== null);

  const hasWeightFields = source === 'weight' || source === 'full' || hasExplicitWeightValues;

  let next = { ...base };

  if (hasFillFields) {
    const sensorStatus = (incoming.sensorStatus ?? incoming.sensor_status ?? base.sensorStatus) as BinStatus['sensorStatus'];
    const distanceCm =
      incoming.distanceCm !== undefined || incoming.distance_cm !== undefined
        ? toFiniteNumber(incoming.distanceCm ?? incoming.distance_cm)
        : base.distanceCm;
    const emptyDistanceCm =
      incoming.emptyDistanceCm !== undefined || incoming.empty_distance_cm !== undefined
        ? toFiniteNumber(incoming.emptyDistanceCm ?? incoming.empty_distance_cm)
        : base.emptyDistanceCm;
    const fullDistanceCm =
      incoming.fullDistanceCm !== undefined || incoming.full_distance_cm !== undefined
        ? toFiniteNumber(incoming.fullDistanceCm ?? incoming.full_distance_cm)
        : base.fullDistanceCm;

    const explicitFillAvail = incoming.fillAvailable ?? incoming.fill_available;
    const fillAvailable =
      typeof explicitFillAvail === 'boolean'
        ? explicitFillAvail
        : (sensorStatus === 'online' || sensorStatus === 'ok') && distanceCm !== null;

    const rawFill = toFiniteNumber(incoming.fillPercentage ?? incoming.fill_percentage);
    const fillPercentage =
      fillAvailable && rawFill !== null
        ? Math.round(Math.max(0, Math.min(100, rawFill)) * 10) / 10
        : null;

    const fillUpdatedAt =
      (incoming.fillUpdatedAt as string | null | undefined) ??
      (incoming.fill_updated_at as string | null | undefined) ??
      base.fillUpdatedAt;

    next = {
      ...next,
      sensorStatus,
      distanceCm,
      emptyDistanceCm,
      fullDistanceCm,
      fillAvailable,
      fillPercentage,
      fillUpdatedAt: fillUpdatedAt ?? null,
      fillReceivedAtMs: fillAvailable ? nowMs : null,
      fillWarningPct: toFiniteNumber(incoming.fillWarningPct ?? incoming.fill_warning_pct) ?? base.fillWarningPct,
      fillCriticalPct: toFiniteNumber(incoming.fillCriticalPct ?? incoming.fill_critical_pct) ?? base.fillCriticalPct,
    };
  }

  if (hasWeightFields) {
    const incomingIsCalibrated = incoming.isCalibrated ?? incoming.is_calibrated;
    const isCalibrated = Boolean(incomingIsCalibrated ?? base.isCalibrated);
    const loadCellConnected = Boolean(incoming.loadCellConnected ?? incoming.load_cell_connected ?? base.loadCellConnected);
    const rawWeightKg = toFiniteNumber(incoming.weightKg ?? incoming.weight_kg);
    const rawWeightG = toFiniteNumber(incoming.weightG ?? incoming.weight_g);
    const holdExistingWeight =
      rawWeightG === null &&
      rawWeightKg === null &&
      base.weightG !== null &&
      base.isCalibrated;
    const weightKg = holdExistingWeight ? base.weightKg : rawWeightKg;
    const weightG = holdExistingWeight ? base.weightG : rawWeightG;
    const effectiveCalibrated = holdExistingWeight ? true : isCalibrated;
    const maxWeightG =
      incoming.maxWeightG !== undefined || incoming.max_weight_g !== undefined
        ? toFiniteNumber(incoming.maxWeightG ?? incoming.max_weight_g)
        : base.maxWeightG;
    const explicitCap = incoming.weightCapacityConfigured ?? incoming.weight_capacity_configured;
    const weightCapacityConfigured =
      typeof explicitCap === 'boolean' ? explicitCap : maxWeightG !== null && maxWeightG > 0;

    const rawWeightPct = toFiniteNumber(incoming.weightPercentage ?? incoming.weight_percentage);
    const weightPercentage =
      effectiveCalibrated && loadCellConnected && weightCapacityConfigured && rawWeightPct !== null
        ? Math.round(Math.max(0, Math.min(100, rawWeightPct)) * 10) / 10
        : holdExistingWeight
          ? base.weightPercentage
          : null;

    const weightDisplay = holdExistingWeight
      ? base.weightDisplay
      : String(
          incoming.weightDisplay ??
            incoming.weight_display ??
            (effectiveCalibrated && weightKg !== null ? `${weightKg.toFixed(2)} kg` : 'Not Calibrated'),
        );
    const loadCellStatus = String(
      incoming.loadCellStatus ??
        incoming.load_cell_status ??
        (loadCellConnected ? 'Load Cell Connected' : 'Load Cell Disconnected'),
    );
    const weightUpdatedAt =
      (incoming.weightUpdatedAt as string | null | undefined) ??
      (incoming.weight_updated_at as string | null | undefined) ??
      base.weightUpdatedAt;

    next = {
      ...next,
      isCalibrated: effectiveCalibrated,
      loadCellConnected,
      loadCellStatus,
      weightKg: effectiveCalibrated ? weightKg : null,
      weightG: effectiveCalibrated ? weightG : null,
      weightPercentage,
      maxWeightG,
      weightCapacityConfigured,
      weightWarningPct: toFiniteNumber(incoming.weightWarningPct ?? incoming.weight_warning_pct) ?? base.weightWarningPct,
      weightCriticalPct: toFiniteNumber(incoming.weightCriticalPct ?? incoming.weight_critical_pct) ?? base.weightCriticalPct,
      weightUpdatedAt: weightUpdatedAt ?? null,
      weightReceivedAtMs: weightPercentage !== null ? nowMs : holdExistingWeight ? base.weightReceivedAtMs : null,
      weightDisplay,
      rawCounts:
        incoming.rawCounts !== undefined || incoming.raw_counts !== undefined
          ? toFiniteNumber(incoming.rawCounts ?? incoming.raw_counts)
          : base.rawCounts,
      signalOk: Boolean(incoming.signalOk ?? incoming.signal_ok ?? base.signalOk),
      weightStatus: String(incoming.weightStatus ?? incoming.weight_status ?? incoming.status ?? base.weightStatus),
      tareOffset:
        incoming.tareOffset !== undefined || incoming.tare_offset !== undefined
          ? toFiniteNumber(incoming.tareOffset ?? incoming.tare_offset)
          : base.tareOffset,
      scaleFactor:
        incoming.scaleFactor !== undefined || incoming.scale_factor !== undefined
          ? toFiniteNumber(incoming.scaleFactor ?? incoming.scale_factor)
          : base.scaleFactor,
    };
  }

  return next;
}

export function isFillReadingFresh(bin: BinStatus, nowMs: number = Date.now()): boolean {
  if (!bin.fillAvailable || bin.fillPercentage === null) return false;
  if (bin.sensorStatus !== 'online' && bin.sensorStatus !== 'ok') return false;
  if (bin.fillReceivedAtMs !== null && nowMs - bin.fillReceivedAtMs > SENSOR_STALE_MS) return false;
  return true;
}

export function isWeightReadingFresh(bin: BinStatus, nowMs: number = Date.now()): boolean {
  if (!bin.isCalibrated || !bin.loadCellConnected || !bin.weightCapacityConfigured || bin.weightPercentage === null) {
    return false;
  }
  if (bin.weightReceivedAtMs !== null && nowMs - bin.weightReceivedAtMs > SENSOR_STALE_MS) return false;
  return true;
}

export function getSystemHealthLevel(state: AppState): SystemHealthLevel {
  const reachable = state.wsConnected || state.systemStatus.backendReachable;
  if (!reachable) return 'offline';
  if (!state.wsConnected || !state.systemStatus.cameraAvailable || state.quotaStatus.quotaExceeded) {
    return 'degraded';
  }
  return 'online';
}

function mapActiveSystemStateToPhase(sysState: SystemState, depositStatus: DepositVerificationStatus): UIWorkflowPhase {
  switch (sysState) {
    case SystemState.PersonDetected:
      return 'APPROACH_DETECTED';
    case SystemState.CameraActive:
      return 'ACTIVE';
    case SystemState.ImageCapture:
      return 'WASTE_DETECTED';
    case SystemState.Classifying:
      return 'CLASSIFYING';
    case SystemState.ClassificationResult:
    case SystemState.ServoOpening:
      return 'BIN_OPENING';
    case SystemState.AwaitingDeposit:
      return 'AWAITING_DEPOSIT';
    case SystemState.LidClosing:
      return 'BIN_CLOSING';
    case SystemState.ManualReview:
      return 'MANUAL_REVIEW';
    case SystemState.Error:
      return 'ERROR';
    case SystemState.Idle:
    default:
      return 'IDLE';
  }
}

function isSortingInProgressPhase(phase: UIWorkflowPhase): boolean {
  return (
    phase === 'WASTE_DETECTED' ||
    phase === 'CLASSIFYING' ||
    phase === 'BIN_OPENING' ||
    phase === 'AWAITING_DEPOSIT' ||
    phase === 'DEPOSIT_CONFIRMED' ||
    phase === 'BIN_CLOSING'
  );
}

export function appReducer(state: AppState, action: AppAction, nowMs: number = Date.now()): AppState {
  switch (action.type) {
    case 'BACKEND_STATE_UPDATE': {
      const {
        state: nextSys,
        targetBin,
        depositConfirmed,
        depositStatus,
        errorMessage,
        frozenImageUrl,
        repositionMessage,
      } = action.payload;

      const resolvedTargetBin =
        targetBin !== undefined
          ? targetBin
          : (state.sortingProgress.targetBin ?? normalizeCategory(state.classificationResult?.category));

      // Handle completion lock: never interrupt active completion overlay / voiceover!
      const completionHeld = state.sortingSuccess || state.voiceoverPlaying;

      if (nextSys === SystemState.Idle) {
        if (completionHeld) {
          // Record backend idle underneath while keeping completion screen & voiceover undisturbed.
          return {
            ...state,
            systemState: SystemState.Idle,
            systemStatus: { ...state.systemStatus, state: SystemState.Idle },
          };
        }
        const nextPhase: UIWorkflowPhase = state.hasInteractedSinceBoot ? 'RETURNING_TO_IDLE' : 'IDLE';
        return {
          ...state,
          systemState: SystemState.Idle,
          uiPhase: nextPhase,
          systemStatus: { ...state.systemStatus, state: SystemState.Idle },
          classificationResult: null,
          sortingProgress: { ...defaultProgress },
          frozenImageUrl: null,
          repositionMessage: null,
          errorMessage: null,
          classificationWarning: null,
        };
      }

      // Duplicate approach event during active sorting or held completion
      if (
        nextSys === SystemState.PersonDetected &&
        (isSortingInProgressPhase(state.uiPhase) || completionHeld)
      ) {
        return {
          ...state,
          systemState: nextSys,
          hasInteractedSinceBoot: true,
          systemStatus: { ...state.systemStatus, state: nextSys },
        };
      }

      let nextProgress = { ...state.sortingProgress };
      let nextClassification = state.classificationResult;
      let nextFrozen = frozenImageUrl !== undefined ? frozenImageUrl : state.frozenImageUrl;
      let nextRepo = repositionMessage !== undefined ? repositionMessage : state.repositionMessage;
      let nextDepositNotice = state.depositNotice;
      let nextError = errorMessage !== undefined ? errorMessage : state.errorMessage;
      let nextClassWarning = state.classificationWarning;

      if (nextSys === SystemState.PersonDetected) {
        nextProgress = { ...defaultProgress };
        nextClassification = null;
        nextFrozen = null;
        nextDepositNotice = null;
        nextError = null;
        nextClassWarning = null;
      } else if (nextSys === SystemState.CameraActive) {
        nextProgress = {
          ...defaultProgress,
        };
        nextClassification = null;
        nextFrozen = null;
        nextError = null;
        if (state.systemState === SystemState.Idle || state.systemState === SystemState.PersonDetected) {
          nextDepositNotice = null;
        }
        // Preserve recoverable classificationWarning when returning from CLASSIFYING failure,
        // clear if transitioning from idle/approach.
        if (state.systemState !== SystemState.Classifying) {
          nextClassWarning = null;
        }
      } else if (nextSys === SystemState.ImageCapture) {
        nextProgress = {
          ...defaultProgress,
          objectDetected: true,
        };
        nextDepositNotice = null;
        nextError = null;
        nextClassWarning = null;
      } else if (nextSys === SystemState.Classifying) {
        nextProgress = {
          ...state.sortingProgress,
          objectDetected: true,
          classified: false,
          binOpening: false,
          waitingForDeposit: false,
          closingBin: false,
        };
      } else if (nextSys === SystemState.ClassificationResult) {
        nextProgress = {
          ...state.sortingProgress,
          objectDetected: true,
          classified: true,
          targetBin: resolvedTargetBin,
        };
      } else if (nextSys === SystemState.ServoOpening) {
        nextProgress = {
          ...state.sortingProgress,
          objectDetected: true,
          classified: true,
          binOpening: true,
          targetBin: resolvedTargetBin,
        };
      } else if (nextSys === SystemState.AwaitingDeposit) {
        nextProgress = {
          ...state.sortingProgress,
          objectDetected: true,
          classified: true,
          binOpening: true,
          waitingForDeposit: true,
          targetBin: resolvedTargetBin,
          depositStatus: 'pending',
        };
      } else if (nextSys === SystemState.LidClosing) {
        // CRITICAL: Never assume confirmed on timeout or servo activation!
        let resolvedDeposit: DepositVerificationStatus = 'unavailable';
        if (depositStatus === 'confirmed' || depositConfirmed === true) {
          resolvedDeposit = 'confirmed';
        } else if (depositStatus === 'unconfirmed' || depositConfirmed === false) {
          resolvedDeposit = 'unconfirmed';
          nextDepositNotice = 'Deposit could not be verified. Please ensure item entered the bin.';
        } else {
          resolvedDeposit = 'unavailable';
          nextDepositNotice = 'Deposit sensor status unavailable.';
        }
        nextProgress = {
          ...state.sortingProgress,
          objectDetected: true,
          classified: true,
          binOpening: true,
          waitingForDeposit: true,
          closingBin: true,
          targetBin: resolvedTargetBin,
          depositStatus: resolvedDeposit,
        };
      } else if (nextSys === SystemState.Error) {
        nextError = errorMessage || state.errorMessage || 'Hardware or classification error occurred.';
      }

      const nextPhase = completionHeld
        ? 'COMPLETED'
        : mapActiveSystemStateToPhase(nextSys, nextProgress.depositStatus);

      return {
        ...state,
        systemState: nextSys,
        uiPhase: nextPhase,
        hasInteractedSinceBoot: true,
        systemStatus: { ...state.systemStatus, state: nextSys },
        sortingProgress: nextProgress,
        classificationResult: nextClassification,
        frozenImageUrl: nextFrozen,
        repositionMessage: nextRepo,
        depositNotice: nextDepositNotice,
        errorMessage: nextError,
        classificationWarning: nextClassWarning,
      };
    }

    case 'SET_BIN_STATUSES': {
      if (!Array.isArray(action.payload)) return state;
      const updated = state.binStatuses.map((base) => {
        const found = action.payload.find((p) => getCanonicalBinNumber(p) === base.binNumber);
        return found ? mergeBinData(base, { ...found, _source: found._source ?? 'full' }, nowMs) : base;
      });
      return { ...state, binStatuses: updated };
    }

    case 'UPDATE_BIN': {
      const targetSlot = getCanonicalBinNumber(action.payload);
      const updated = state.binStatuses.map((base) =>
        base.binNumber === targetSlot ? mergeBinData(base, action.payload, nowMs) : base,
      );
      return { ...state, binStatuses: updated };
    }

    case 'SET_CLASSIFICATION': {
      const cr = action.payload;
      const cat = cr ? normalizeCategory(cr.category ?? cr.binId) : state.sortingProgress.targetBin;
      return {
        ...state,
        classificationResult: cr,
        sortingProgress: cr
          ? {
              ...state.sortingProgress,
              objectDetected: true,
              classified: true,
              targetBin: cat ?? state.sortingProgress.targetBin,
            }
          : state.sortingProgress,
      };
    }

    case 'SET_SORTING_PROGRESS':
      return { ...state, sortingProgress: { ...state.sortingProgress, ...action.payload } };

    case 'RESET_SORTING_PROGRESS':
      return { ...state, sortingProgress: { ...defaultProgress } };

    case 'SET_DAILY_STATS':
      return { ...state, dailyStats: { ...state.dailyStats, ...action.payload } };

    case 'SET_SYSTEM_STATUS':
      return { ...state, systemStatus: { ...state.systemStatus, ...action.payload } };

    case 'SET_QUOTA_STATUS': {
      const q = state.quotaStatus;
      const n = action.payload;
      if (
        q.quotaExceeded === n.quotaExceeded &&
        q.message === n.message &&
        q.retryAfterSeconds === n.retryAfterSeconds
      ) {
        return state;
      }
      return { ...state, quotaStatus: n };
    }

    case 'SET_WS_CONNECTED':
      return {
        ...state,
        wsConnected: action.payload,
        systemStatus: {
          ...state.systemStatus,
          isOnline: action.payload || state.systemStatus.backendReachable,
        },
      };

    case 'SET_FROZEN_IMAGE':
      if (state.frozenImageUrl === action.payload) return state;
      return { ...state, frozenImageUrl: action.payload };

    case 'SET_REPOSITION_MESSAGE':
      if (state.repositionMessage === action.payload) return state;
      return { ...state, repositionMessage: action.payload };

    case 'SET_DEPOSIT_UNCONFIRMED':
      return {
        ...state,
        sortingSuccess: false,
        depositNotice: action.payload.message || 'Deposit could not be confirmed.',
        sortingProgress: {
          ...state.sortingProgress,
          targetBin: action.payload.targetBin ?? state.sortingProgress.targetBin,
          depositStatus: 'unconfirmed',
        },
      };

    case 'SET_ERROR':
      return {
        ...state,
        errorMessage: action.payload.message,
        classificationWarning:
          state.systemState !== SystemState.Error ? action.payload.message : state.classificationWarning,
      };

    case 'TRIGGER_SORTING_SUCCESS':
      return {
        ...state,
        sortingSuccess: true,
        voiceoverPlaying: true,
        uiPhase: 'COMPLETED',
        depositNotice: null,
        sortingProgress: {
          ...state.sortingProgress,
          objectDetected: true,
          classified: true,
          binOpening: true,
          waitingForDeposit: true,
          closingBin: true,
          depositStatus: 'confirmed',
          cycleClosed: true,
        },
      };

    case 'CLEAR_SORTING_SUCCESS': {
      const isCurrentlyIdle = state.systemState === SystemState.Idle;
      const nextPhase: UIWorkflowPhase = isCurrentlyIdle
        ? 'RETURNING_TO_IDLE'
        : mapActiveSystemStateToPhase(state.systemState, 'pending');
      return {
        ...state,
        sortingSuccess: false,
        voiceoverPlaying: false,
        uiPhase: nextPhase,
        classificationResult: null,
        frozenImageUrl: null,
        repositionMessage: null,
        depositNotice: null,
        sortingProgress: { ...defaultProgress },
      };
    }

    case 'RETURN_TO_IDLE_EXPIRED': {
      if (
        state.uiPhase !== 'RETURNING_TO_IDLE' ||
        state.systemState !== SystemState.Idle ||
        state.sortingSuccess ||
        state.voiceoverPlaying
      ) {
        return state;
      }
      return {
        ...state,
        uiPhase: 'IDLE',
        classificationResult: null,
        frozenImageUrl: null,
        repositionMessage: null,
        depositNotice: null,
        errorMessage: null,
        classificationWarning: null,
        sortingProgress: { ...defaultProgress },
      };
    }

    case 'FORCE_IDLE_RESET':
      return {
        ...state,
        systemState: SystemState.Idle,
        uiPhase: 'IDLE',
        sortingSuccess: false,
        voiceoverPlaying: false,
        classificationResult: null,
        frozenImageUrl: null,
        repositionMessage: null,
        depositNotice: null,
        errorMessage: null,
        classificationWarning: null,
        sortingProgress: { ...defaultProgress },
      };

    default:
      return state;
  }
}

let state: AppState = createInitialState();
const listeners = new Set<() => void>();
let notifyScheduled = false;
let returnToIdleTimer: ReturnType<typeof setTimeout> | null = null;
let statusPollTimer: ReturnType<typeof setInterval> | null = null;
let lastKnownIstDate: string = getIstDateKey();

function clearReturnToIdleTimer(): void {
  if (returnToIdleTimer !== null) {
    clearTimeout(returnToIdleTimer);
    returnToIdleTimer = null;
  }
}

function syncReturnToIdleTimer(prevPhase: UIWorkflowPhase, nextState: AppState): void {
  if (nextState.uiPhase !== 'RETURNING_TO_IDLE') {
    clearReturnToIdleTimer();
    return;
  }
  if (prevPhase !== 'RETURNING_TO_IDLE' || returnToIdleTimer === null) {
    clearReturnToIdleTimer();
    returnToIdleTimer = setTimeout(() => {
      returnToIdleTimer = null;
      dispatch({ type: 'RETURN_TO_IDLE_EXPIRED' });
    }, RETURN_TO_IDLE_DELAY_MS);
  }
}

function scheduleNotify(): void {
  if (notifyScheduled) return;
  notifyScheduled = true;

  const flush = () => {
    notifyScheduled = false;
    listeners.forEach((l) => l());
  };

  if (typeof requestAnimationFrame === 'function') {
    requestAnimationFrame(flush);
  } else {
    setTimeout(flush, 16);
  }
}

export function getState(): AppState {
  return state;
}

export function dispatch(action: AppAction): void {
  const prevState = state;
  state = appReducer(state, action);
  syncReturnToIdleTimer(prevState.uiPhase, state);
  if (state !== prevState) {
    scheduleNotify();
  }
}

export function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function applyRawStats(data: RawDailyStatsResponse): void {
  const glassMetal = Number(data.glassMetal ?? data.glass_metal_count ?? 0);
  const recyclable = Number(data.recyclable ?? data.recyclable_count ?? 0);
  const nonRecyclable = Number(data.nonRecyclable ?? data.non_recyclable_count ?? 0);
  const total = Number(data.totalItems ?? data.total_items ?? glassMetal + recyclable + nonRecyclable);
  const istDate = getIstDateKey();
  lastKnownIstDate = istDate;

  dispatch({
    type: 'SET_DAILY_STATS',
    payload: {
      totalItems: total,
      glassMetal,
      recyclable,
      nonRecyclable,
      loading: false,
      available: true,
      lastUpdatedIstDate: istDate,
      lastFetchedAtMs: Date.now(),
    },
  });
}

export async function refreshStatsFromBackend(): Promise<void> {
  try {
    const data = await getTodayStats();
    applyRawStats(data);
  } catch {
    dispatch({
      type: 'SET_DAILY_STATS',
      payload: {
        loading: false,
        available: false,
      },
    });
  }
}

export async function refreshBinsFromBackend(): Promise<void> {
  try {
    const data = await getBinStatuses();
    if (Array.isArray(data)) {
      dispatch({
        type: 'SET_BIN_STATUSES',
        payload: data.map((row) => ({ ...row, _source: 'full' as const })),
      });
    }
  } catch {
    // Keep existing bin snapshots; freshness checks handle staleness
  }
}

export async function refreshSystemStatusFromBackend(): Promise<void> {
  try {
    const data = await getSystemStatus();
    dispatch({ type: 'SET_SYSTEM_STATUS', payload: mapRawSystemStatus(data) });
    if (data.gemini_quota) {
      dispatch({
        type: 'SET_QUOTA_STATUS',
        payload: {
          quotaExceeded: Boolean(data.gemini_quota.quota_exceeded),
          message: data.gemini_quota.message || '',
          retryAfterSeconds: Number(data.gemini_quota.retry_after_seconds || 0),
        },
      });
    }
    if (data.state && !state.voiceoverPlaying && !state.sortingSuccess) {
      // Recover cleanly if backend restarted in a different state (e.g., idle)
      if (data.state !== state.systemState) {
        dispatch({ type: 'BACKEND_STATE_UPDATE', payload: { state: data.state } });
      }
    }
  } catch {
    dispatch({
      type: 'SET_SYSTEM_STATUS',
      payload: {
        backendReachable: false,
        isOnline: state.wsConnected,
        cameraAvailable: false,
      },
    });
  }
}

export async function refreshAllFromBackend(): Promise<void> {
  await Promise.allSettled([
    refreshSystemStatusFromBackend(),
    refreshBinsFromBackend(),
    refreshStatsFromBackend(),
  ]);
}

export function checkIstDateRollover(): void {
  const currentIst = getIstDateKey();
  if (currentIst !== lastKnownIstDate) {
    lastKnownIstDate = currentIst;
    void refreshStatsFromBackend();
  }
}

export async function initStore(): Promise<void> {
  await refreshAllFromBackend();

  if (statusPollTimer !== null) clearInterval(statusPollTimer);
  statusPollTimer = setInterval(() => {
    checkIstDateRollover();
    void refreshSystemStatusFromBackend();
    void refreshBinsFromBackend();
  }, STATUS_POLL_INTERVAL_MS);
}

export function cleanupStore(): void {
  clearReturnToIdleTimer();
  if (statusPollTimer !== null) {
    clearInterval(statusPollTimer);
    statusPollTimer = null;
  }
}

export function resetStoreForTests(): void {
  cleanupStore();
  state = createInitialState();
  lastKnownIstDate = getIstDateKey();
}
