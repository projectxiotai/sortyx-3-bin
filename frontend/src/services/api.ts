import type { MqttIngestStatus, SystemState, SystemStatus } from '../types';

const API_BASE = ((import.meta as { env?: Record<string, string> })?.env?.VITE_API_URL ?? '').replace(/\/$/, '');
const REQUEST_TIMEOUT_MS = 5000;

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const controller = typeof AbortController === 'function' ? new AbortController() : null;
  const timeoutId = controller
    ? setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS)
    : null;

  try {
    const res = await fetch(`${API_BASE}${path}`, {
      headers: { 'Content-Type': 'application/json' },
      signal: controller?.signal,
      ...options,
    });
    if (!res.ok) {
      throw new Error(`API ${res.status}: ${res.statusText}`);
    }
    return (await res.json()) as T;
  } finally {
    if (timeoutId !== null) clearTimeout(timeoutId);
  }
}

export interface RawSystemStatusResponse {
  state?: SystemState;
  simulation_mode?: boolean;
  camera_available?: boolean;
  servo_connected?: boolean;
  sensor_statuses?: Record<string, string>;
  gemini_quota?: {
    quota_exceeded?: boolean;
    message?: string;
    retry_after_seconds?: number;
  };
  version?: string;
}

export interface RawDailyStatsResponse {
  total_items?: number;
  glass_metal_count?: number;
  recyclable_count?: number;
  non_recyclable_count?: number;
  totalItems?: number;
  glassMetal?: number;
  recyclable?: number;
  nonRecyclable?: number;
}

export interface RawCameraStatusResponse {
  is_connected?: boolean;
  index?: number;
  device_name?: string;
  resolution?: string;
  fps?: number;
}

export function getApiBase(): string {
  return API_BASE;
}

export async function getSystemStatus(): Promise<RawSystemStatusResponse> {
  return request<RawSystemStatusResponse>('/api/status');
}

export function mapRawSystemStatus(data: RawSystemStatusResponse): Partial<SystemStatus> {
  return {
    state: data.state,
    isOnline: true,
    backendReachable: true,
    simulationMode: Boolean(data.simulation_mode),
    cameraAvailable: Boolean(data.camera_available),
    servoConnected: Boolean(data.servo_connected),
    sensorStatuses: data.sensor_statuses || {},
    version: data.version,
  };
}

export function getBinStatuses(): Promise<Record<string, unknown>[]> {
  return request<Record<string, unknown>[]>('/api/bins');
}

export function getTodayStats(): Promise<RawDailyStatsResponse> {
  return request<RawDailyStatsResponse>('/api/stats/today');
}

export function getCameraStatus(): Promise<RawCameraStatusResponse> {
  return request<RawCameraStatusResponse>('/api/camera/status');
}

export function getMqttIngestStatus(): Promise<MqttIngestStatus> {
  return request<MqttIngestStatus>('/api/mqtt/status');
}

export function triggerEmergencyStop(): Promise<{ status: string; message: string }> {
  return request('/api/emergency-stop', { method: 'POST' });
}
