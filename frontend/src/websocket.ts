import { dispatch, getState, normalizeCategory, refreshAllFromBackend } from './store';
import { SystemState, type DepositVerificationStatus, type WSMessage } from './types';
import { announceDeposit, announceManualReview, cancelSpeech, resetAnnouncementGuard } from './services/voice';

const RECONNECT_BASE_MS = 1000;
const RECONNECT_MAX_MS = 30000;
const HEARTBEAT_INTERVAL_MS = 25000;

let ws: WebSocket | null = null;
let reconnectAttempt = 0;
let heartbeatTimer: ReturnType<typeof setInterval> | undefined;
let reconnectTimer: ReturnType<typeof setTimeout> | undefined;

/** Transaction key for voice deduplication. */
let _txCounter = 0;

function getWsUrl(): string {
  const envUrl = (import.meta as { env?: Record<string, string> })?.env?.VITE_WS_URL;
  if (envUrl) return envUrl;
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${proto}//${window.location.host}/ws`;
}

function stopHeartbeat(): void {
  if (heartbeatTimer) {
    clearInterval(heartbeatTimer);
    heartbeatTimer = undefined;
  }
}

function startHeartbeat(socket: WebSocket): void {
  stopHeartbeat();
  heartbeatTimer = setInterval(() => {
    if (socket.readyState === WebSocket.OPEN) {
      socket.send('ping');
    }
  }, HEARTBEAT_INTERVAL_MS);
}

function isClassificationTimeoutError(errorCode: unknown, message: string): boolean {
  const code = typeof errorCode === 'string' ? errorCode.toUpperCase() : '';
  if (code === 'AI_TIMEOUT' || code === 'CLOUD_RUN_TIMEOUT') return true;
  const isClassificationCode =
    code === 'AI_CLASSIFICATION_FAILED' ||
    code === 'AI_CLASSIFICATION_ERROR';
  if (!isClassificationCode && code !== '') return false;
  return /\b(timed?\s*out|timeout|504)\b/i.test(message);
}

export function handleWSMessage(msg: WSMessage): void {
  switch (msg.type) {
    case 'state_change':
    case 'state_update': {
      const p = ((msg.payload || msg) as Record<string, unknown>) || {};
      const rawState = p.state as SystemState | undefined;
      if (!rawState) break;

      const ctx = (p.context as Record<string, unknown> | undefined) || {};
      const targetBin = normalizeCategory(ctx.target_bin ?? ctx.category);
      const depositConfirmed =
        typeof ctx.deposit_confirmed === 'boolean' ? ctx.deposit_confirmed : null;
      const depositStatus = ctx.deposit_status as DepositVerificationStatus | undefined;
      const errorMessage = typeof ctx.error_message === 'string' ? ctx.error_message : null;
      const frozenImageUrl =
        typeof ctx.frozen_image_url === 'string' ? ctx.frozen_image_url : undefined;
      const repositionMessage =
        ctx.reposition_message !== undefined
          ? (typeof ctx.reposition_message === 'string' ? ctx.reposition_message : null)
          : undefined;

      if (rawState === SystemState.PersonDetected) {
        _txCounter += 1;
        resetAnnouncementGuard();
        if (!getState().sortingSuccess && !getState().voiceoverPlaying) {
          cancelSpeech();
        }
      }

      dispatch({
        type: 'BACKEND_STATE_UPDATE',
        payload: {
          state: rawState,
          targetBin,
          depositConfirmed,
          depositStatus,
          errorMessage,
          frozenImageUrl,
          repositionMessage,
        },
      });

      if (rawState === SystemState.ServoOpening) {
        const cr = getState().classificationResult;
        const binCat = normalizeCategory(cr?.category ?? targetBin);
        if (cr && !cr.requiresManualReview && !cr.isHazardous && binCat) {
          const displayName =
            binCat === 'glass_metal'
              ? 'Glass and Metal'
              : binCat === 'recyclable'
              ? 'Recyclable'
              : 'Non-Recyclable';
          const txKey = `tx-${_txCounter}-${cr.wasteName}-${binCat}`;
          announceDeposit(displayName, txKey);
        }
      } else if (rawState === SystemState.ManualReview) {
        const cr = getState().classificationResult;
        const txKey = `manual-${_txCounter}-${cr?.wasteName || 'review'}`;
        announceManualReview(cr, txKey);
      } else if (rawState === SystemState.Idle) {
        resetAnnouncementGuard();
      }
      break;
    }

    case 'bin_update':
    case 'bin_status_update': {
      const p = ((msg.payload || msg) as Record<string, unknown>) || {};
      const binKey = p.bin_id || p.id || p.category;
      if (binKey) {
        const hasRealWeight =
          p.is_calibrated !== null &&
          p.is_calibrated !== undefined &&
          p.load_cell_connected !== null &&
          p.load_cell_connected !== undefined;
        dispatch({
          type: 'UPDATE_BIN',
          payload: {
            ...p,
            _source: hasRealWeight ? 'full' : 'fill',
          },
        });
      }
      break;
    }

    case 'weight_update': {
      const p = ((msg.payload || msg) as Record<string, unknown>) || {};
      const binKey = p.bin_id || p.id || p.category;
      if (binKey) {
        dispatch({
          type: 'UPDATE_BIN',
          payload: {
            ...p,
            _source: 'weight',
          },
        });
      }
      break;
    }

    case 'bins_status':
      if (Array.isArray(msg.payload)) {
        dispatch({
          type: 'SET_BIN_STATUSES',
          payload: msg.payload.map((b) => ({ ...(b as Record<string, unknown>), _source: 'full' as const })),
        });
      }
      break;

    case 'classification_result':
    case 'classification_update': {
      const p = (msg.payload || msg) as Record<string, unknown>;
      const imgUrl = (p.image_url || p.imageUrl || p.frozen_image_url) as string | undefined;
      const mapped = {
        wasteName: String(p.waste_name || p.wasteName || 'Unknown Item'),
        category: normalizeCategory(p.category ?? p.bin_id ?? p.binId),
        confidence: Number(p.confidence ?? 0),
        reason: String(p.reason || ''),
        isHazardous: Boolean(p.is_hazardous || p.isHazardous),
        requiresManualReview: Boolean(p.requires_manual_review || p.requiresManualReview),
        binId: (p.bin_id || p.binId) as string | undefined,
        imageUrl: imgUrl,
      };
      dispatch({ type: 'SET_CLASSIFICATION', payload: mapped });
      if (imgUrl) {
        dispatch({ type: 'SET_FROZEN_IMAGE', payload: imgUrl });
      }
      if (mapped.requiresManualReview || mapped.isHazardous) {
        const txKey = `manual-${_txCounter}-${mapped.wasteName}`;
        announceManualReview(mapped, txKey);
      }
      break;
    }

    case 'sorting_success':
    case 'sorting_completed':
      dispatch({ type: 'TRIGGER_SORTING_SUCCESS' });
      break;

    case 'deposit_unconfirmed': {
      const p = (msg.payload || msg) as Record<string, unknown>;
      dispatch({
        type: 'SET_DEPOSIT_UNCONFIRMED',
        payload: {
          targetBin: normalizeCategory(p.target_bin),
          message: typeof p.message === 'string' ? p.message : 'Deposit could not be confirmed.',
        },
      });
      break;
    }

    case 'quota_update': {
      const p = (msg.payload || msg) as Record<string, unknown>;
      dispatch({
        type: 'SET_QUOTA_STATUS',
        payload: {
          quotaExceeded: Boolean(p.quota_exceeded ?? p.quotaExceeded),
          message: String(p.message || ''),
          retryAfterSeconds: Number(p.retry_after_seconds ?? p.retryAfterSeconds ?? 0),
        },
      });
      break;
    }

    case 'error': {
      const p = (msg.payload || msg) as Record<string, unknown>;
      const errMsg = String(p.message || 'An unexpected error occurred.');
      if (isClassificationTimeoutError(p.error_code, errMsg)) {
        break;
      }
      if (p.error_code === 'GEMINI_QUOTA_EXCEEDED' || p.error_code === 'AI_QUOTA_EXCEEDED') {
        dispatch({
          type: 'SET_QUOTA_STATUS',
          payload: {
            quotaExceeded: true,
            message: errMsg,
            retryAfterSeconds: Number(p.retry_delay_seconds ?? 60),
          },
        });
      }
      dispatch({ type: 'SET_ERROR', payload: { message: errMsg } });
      break;
    }

    case 'daily_stats': {
      const p = ((msg.payload || msg) as Record<string, unknown>) || {};
      const glassMetal = Number(p.glassMetal ?? p.glass_metal_count ?? 0);
      const recyclable = Number(p.recyclable ?? p.recyclable_count ?? 0);
      const nonRecyclable = Number(p.nonRecyclable ?? p.non_recyclable_count ?? 0);
      const total = Number(p.totalItems ?? p.total_items ?? glassMetal + recyclable + nonRecyclable);
      dispatch({
        type: 'SET_DAILY_STATS',
        payload: {
          totalItems: total,
          glassMetal,
          recyclable,
          nonRecyclable,
          loading: false,
          available: true,
          lastFetchedAtMs: Date.now(),
        },
      });
      break;
    }

    case 'system_status':
      dispatch({ type: 'SET_SYSTEM_STATUS', payload: msg.payload as Record<string, unknown> });
      break;

    // Telemetry ingested from the device over MQTT (bins payload is already
    // normalized to waste categories by the backend MQTT service).
    case 'mqtt_telemetry': {
      const bins = (msg as { bins?: Record<string, Record<string, unknown>> }).bins ||
        ((msg.payload as Record<string, unknown> | undefined)?.bins as
          Record<string, Record<string, unknown>> | undefined) ||
        {};
      for (const [category, data] of Object.entries(bins)) {
        const cat = normalizeCategory(category);
        if (!cat) continue;
        const hasWeight = data.weight_g !== undefined && data.weight_g !== null;
        const incoming: Record<string, unknown> = {
          ...data,
          category: cat,
          _source: hasWeight ? 'full' : 'fill',
        };
        dispatch({ type: 'UPDATE_BIN', payload: incoming as never });
      }
      break;
    }

    // Device heartbeat published over MQTT.
    case 'device_status': {
      const p = (msg.payload || msg) as Record<string, unknown>;
      dispatch({
        type: 'SET_SYSTEM_STATUS',
        payload: {
          mqttDeviceId: String(msg.device_id ?? p.device_id ?? ''),
          mqttStatus: String(p.status ?? 'online'),
          mqttLastSeenAt: String(p.timestamp ?? new Date().toISOString()),
        },
      });
      break;
    }

    case 'idle':
      dispatch({
        type: 'BACKEND_STATE_UPDATE',
        payload: { state: SystemState.Idle },
      });
      resetAnnouncementGuard();
      break;

    case 'pong':
      break;

    default:
      break;
  }
}

export function connectWebSocket(): void {
  if (ws && ws.readyState < WebSocket.CLOSING) return;

  const url = getWsUrl();
  const socket = new WebSocket(url);
  ws = socket;

  socket.onopen = () => {
    console.info('[WS] Connected to', url);
    reconnectAttempt = 0;
    dispatch({ type: 'SET_WS_CONNECTED', payload: true });
    startHeartbeat(socket);
    // Sync stats, bin status, and current state immediately on connect/reconnect
    void refreshAllFromBackend();
  };

  socket.onmessage = (event) => {
    if (event.data === 'pong') return;
    try {
      const data = JSON.parse(event.data) as WSMessage;
      handleWSMessage(data);
    } catch {
      // Ignore malformed frames
    }
  };

  socket.onerror = (err) => {
    console.warn('[WS] Error:', err);
  };

  socket.onclose = () => {
    console.info('[WS] Disconnected');
    dispatch({ type: 'SET_WS_CONNECTED', payload: false });
    stopHeartbeat();
    ws = null;

    const delay = Math.min(RECONNECT_BASE_MS * 2 ** reconnectAttempt, RECONNECT_MAX_MS);
    reconnectAttempt += 1;
    if (reconnectTimer) clearTimeout(reconnectTimer);
    reconnectTimer = setTimeout(connectWebSocket, delay);
  };
}

export function disconnectWebSocket(): void {
  stopHeartbeat();
  if (reconnectTimer) clearTimeout(reconnectTimer);
  if (ws) {
    ws.close();
    ws = null;
  }
}
