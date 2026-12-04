import styles from '../styles/Header.module.css';
import logoImg from '../assets/SortyxLogo.png';
import { checkIstDateRollover, type AppState } from '../store';
import { getMqttIngestStatus } from '../services/api';
import { startClock } from '../time';
import type { MqttIngestStatus } from '../types';

const MQTT_POLL_INTERVAL_MS = 15000;

export function renderHeader(): { el: HTMLElement; update: (state: AppState) => void } {
  const root = document.createElement('header');
  root.className = styles.header;

  root.innerHTML = `
    <div class="${styles.brand}">
      <img src="${logoImg}" alt="Sortyx Logo" class="${styles.logo}" />
      <div class="${styles.brandText}">
        <span class="${styles.title}">SORTYX SMART BIN</span>
      </div>
    </div>
    <div class="${styles.info}">
      <span class="${styles.mqttPill} ${styles.mqttIdle}" data-mqtt-pill style="display: none;">
        <span class="${styles.mqttDot} ${styles.mqttDotIdle}" data-mqtt-dot></span>
        <span data-mqtt-label>MQTT</span>
      </span>
      <div class="${styles.timeBlock}">
        <div class="${styles.time}" data-time>--:--</div>
        <div class="${styles.date}" data-date>---</div>
      </div>
    </div>
  `;

  const timeEl = root.querySelector('[data-time]') as HTMLElement;
  const dateEl = root.querySelector('[data-date]') as HTMLElement;
  const mqttPillEl = root.querySelector('[data-mqtt-pill]') as HTMLElement;
  const mqttDotEl = root.querySelector('[data-mqtt-dot]') as HTMLElement;
  const mqttLabelEl = root.querySelector('[data-mqtt-label]') as HTMLElement;

  let lastIstDate = '';
  startClock(({ time, date, istDateKey }) => {
    timeEl.textContent = time;
    dateEl.textContent = date;
    if (lastIstDate && lastIstDate !== istDateKey) {
      checkIstDateRollover();
    }
    lastIstDate = istDateKey;
  });

  // --- MQTT ingestion health (polled from GET /api/mqtt/status) ------------
  let lastMqttKey = '';
  let mqttCount: number | null = null;

  function renderMqtt(s: MqttIngestStatus | null): void {
    let mode: 'online' | 'idle' | 'error' | 'hidden';
    let label: string;
    if (s && s.enabled && s.started) {
      mode = 'online';
      label = s.message_count && s.message_count > 0 ? `MQTT · ${s.message_count} msgs` : 'MQTT Live';
    } else if (s && s.enabled && !s.started) {
      mode = 'error';
      label = 'MQTT Offline';
    } else if (s && !s.enabled) {
      mode = 'hidden';
      label = '';
    } else {
      mode = 'idle';
      label = 'MQTT';
    }
    const key = `${mode}|${label}`;
    if (key === lastMqttKey) return;
    lastMqttKey = key;
    if (mode === 'hidden') {
      mqttPillEl.style.display = 'none';
      return;
    }
    mqttPillEl.style.display = '';
    mqttLabelEl.textContent = label;
    const dotClass =
      mode === 'online'
        ? styles.mqttDotOnline
        : mode === 'error'
        ? styles.mqttDotError
        : styles.mqttDotIdle;
    mqttDotEl.className = `${styles.mqttDot} ${dotClass}`;
    mqttPillEl.className = `${styles.mqttPill} ${
      mode === 'online' ? styles.mqttOnline : mode === 'error' ? styles.mqttError : styles.mqttIdle
    }`;
  }

  async function pollMqtt(): Promise<void> {
    try {
      const s = await getMqttIngestStatus();
      mqttCount = typeof s.message_count === 'number' ? s.message_count : mqttCount;
      renderMqtt(s);
    } catch {
      renderMqtt({ enabled: false, started: false });
    }
  }

  void pollMqtt();
  const mqttTimer = setInterval(() => void pollMqtt(), MQTT_POLL_INTERVAL_MS);

  function update(_state: AppState): void {
    // System status badge is rendered inside CameraFeed header;
    // MQTT pill updates via its own poll + device_status WS pushes.
    void mqttCount;
  }

  // Stop polling if the header ever gets removed from the DOM.
  const observer = new MutationObserver(() => {
    if (!root.isConnected) {
      clearInterval(mqttTimer);
      observer.disconnect();
    }
  });
  observer.observe(document.body, { childList: true, subtree: true });

  return { el: root, update };
}
