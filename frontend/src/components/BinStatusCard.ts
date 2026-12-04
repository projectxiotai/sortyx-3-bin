import styles from '../styles/BinStatus.module.css';
import { isFillReadingFresh, isWeightReadingFresh } from '../store';
import type { BinStatus, WasteCategory } from '../types';

export interface BinColorConfig {
  binNumber: 1 | 2 | 3;
  category: WasteCategory;
  displayName: string;
  title: string;
  themeClass: string;
  cssVarPrefix: '--bin-glass' | '--bin-recyclable' | '--bin-non-recyclable';
  color: string;
  brightColor: string;
  cardBg: string;
  borderColor: string;
  titleColor: string;
}

export const BIN_COLOR_CONFIG: Record<1 | 2 | 3, BinColorConfig> = {
  1: {
    binNumber: 1,
    category: 'glass_metal',
    displayName: 'Glass/Metal',
    title: 'GLASS / METAL',
    themeClass: styles.cardGlassMetal,
    cssVarPrefix: '--bin-glass',
    color: '#2563eb',
    brightColor: '#3b82f6',
    cardBg: '#08142b',
    borderColor: '#3b82f6',
    titleColor: '#93c5fd',
  },
  2: {
    binNumber: 2,
    category: 'recyclable',
    displayName: 'Recyclable',
    title: 'RECYCLABLE',
    themeClass: styles.cardRecyclable,
    cssVarPrefix: '--bin-recyclable',
    color: '#16a34a',
    brightColor: '#22c55e',
    cardBg: '#071f14',
    borderColor: '#22c55e',
    titleColor: '#86efac',
  },
  3: {
    binNumber: 3,
    category: 'non_recyclable',
    displayName: 'Non-Recyclable',
    title: 'NON-RECYCLABLE',
    themeClass: styles.cardNonRecyclable,
    cssVarPrefix: '--bin-non-recyclable',
    color: '#64748b',
    brightColor: '#94a3b8',
    cardBg: '#141821',
    borderColor: '#94a3b8',
    titleColor: '#e2e8f0',
  },
};

export function getBinConfig(bin: Pick<BinStatus, 'category' | 'id' | 'binNumber'>): BinColorConfig {
  const cat = String(bin.category || bin.id || '').toLowerCase().replace('-', '_');
  if (cat.includes('non') || bin.binNumber === 3) return BIN_COLOR_CONFIG[3];
  if (cat.includes('glass') || cat.includes('metal') || bin.binNumber === 1) return BIN_COLOR_CONFIG[1];
  if (cat.includes('recycl') || bin.binNumber === 2) return BIN_COLOR_CONFIG[2];
  return BIN_COLOR_CONFIG[1];
}

function getFillAvailabilityLabel(bin: BinStatus, nowMs: number): string {
  if (isFillReadingFresh(bin, nowMs)) {
    const pct = bin.fillPercentage ?? 0;
    if (pct >= bin.fillCriticalPct) return 'Critical';
    if (pct >= bin.fillWarningPct) return 'Warning';
    return 'Normal';
  }
  if (bin.fillAvailable && bin.fillReceivedAtMs !== null) return 'Stale';
  switch (bin.sensorStatus) {
    case 'not_configured':
      return 'Unconfigured';
    case 'simulation':
      return 'Simulation';
    case 'offline':
      return 'Offline';
    case 'error':
      return 'Sensor Error';
    default:
      return 'Unavailable';
  }
}

function getWeightAvailabilityLabel(bin: BinStatus, nowMs: number): string {
  if (isWeightReadingFresh(bin, nowMs)) {
    const pct = bin.weightPercentage ?? 0;
    if (pct >= bin.weightCriticalPct) return 'Critical';
    if (pct >= bin.weightWarningPct) return 'Warning';
    return 'Normal';
  }
  if (bin.weightStatus === 'simulation') return 'Simulation';
  if (!bin.loadCellConnected) return 'Disconnected';
  if (!bin.isCalibrated) return 'Not Calibrated';
  if (!bin.weightCapacityConfigured) return 'Cap. Unset';
  if (bin.weightReceivedAtMs !== null) return 'Stale';
  return 'Unavailable';
}

export function renderBinStatusCard(initial: BinStatus): {
  el: HTMLElement;
  update: (bin: BinStatus, isSelected: boolean, isLidOpen: boolean) => void;
} {
  const cfg = getBinConfig(initial);

  const root = document.createElement('article');
  root.className = `${styles.card} ${cfg.themeClass}`;
  root.dataset.binTheme = cfg.category;

  root.innerHTML = `
    <div class="${styles.cardTop}">
      <div class="${styles.binNameGroup}">
        <span class="${styles.binDot}"></span>
        <span class="${styles.binTitle}">${cfg.title}</span>
      </div>
      <span class="${styles.healthTag}" data-top-badge>STANDBY</span>
    </div>
    <div class="${styles.metricsRow}">
      <div class="${styles.sideMetric} ${styles.sideMetricLeft}">
        <span class="${styles.metricPct}" data-fill-pct>—</span>
        <span class="${styles.metricLabel}">FILL LEVEL</span>
        <span class="${styles.metricStatus}" data-fill-status>Unavailable</span>
      </div>
      <div class="${styles.binGraphicWrap}" aria-hidden="true">
        <div class="${styles.binLid}" data-bin-lid></div>
        <div class="${styles.binVessel}" data-bin-vessel>
          <div class="${styles.binFillLayer}" data-bin-fill>
            <div class="${styles.binFillSurfaceLine}"></div>
          </div>
        </div>
      </div>
      <div class="${styles.sideMetric} ${styles.sideMetricRight}">
        <span class="${styles.metricPct}" data-weight-pct>—</span>
        <span class="${styles.metricLabel}">WEIGHT</span>
        <span class="${styles.metricStatus}" data-weight-status>Unavailable</span>
      </div>
    </div>
  `;

  const topBadgeEl = root.querySelector('[data-top-badge]') as HTMLElement;
  const fillPctEl = root.querySelector('[data-fill-pct]') as HTMLElement;
  const fillStatusEl = root.querySelector('[data-fill-status]') as HTMLElement;
  const binLidEl = root.querySelector('[data-bin-lid]') as HTMLElement;
  const binVesselEl = root.querySelector('[data-bin-vessel]') as HTMLElement;
  const binFillEl = root.querySelector('[data-bin-fill]') as HTMLElement;
  const weightPctEl = root.querySelector('[data-weight-pct]') as HTMLElement;
  const weightStatusEl = root.querySelector('[data-weight-status]') as HTMLElement;

  let lastRenderKey = '';

  function update(bin: BinStatus, isSelected: boolean, isLidOpen: boolean): void {
    const nowMs = Date.now();
    const fillFresh = isFillReadingFresh(bin, nowMs);
    const weightFresh = isWeightReadingFresh(bin, nowMs);
    const fillPct = fillFresh && bin.fillPercentage !== null ? Math.round(bin.fillPercentage) : null;
    const weightPct = weightFresh && bin.weightPercentage !== null ? Math.round(bin.weightPercentage) : null;
    const distCm = fillFresh && bin.distanceCm !== null ? Number(bin.distanceCm).toFixed(1) : null;
    const weightGramsText =
      bin.isCalibrated && bin.weightG !== null
        ? bin.weightG >= 1000
          ? `${(bin.weightG / 1000).toFixed(2)} kg`
          : `${bin.weightG.toFixed(1)} g`
        : null;
    const fillLabel = getFillAvailabilityLabel(bin, nowMs);
    const weightLabel = getWeightAvailabilityLabel(bin, nowMs);

    const key = [
      fillPct ?? 'na',
      distCm ?? 'na',
      weightPct ?? 'na',
      weightGramsText ?? 'na',
      fillLabel,
      weightLabel,
      isSelected ? '1' : '0',
      isLidOpen ? '1' : '0',
    ].join('|');
    if (key === lastRenderKey) return;
    lastRenderKey = key;

    const anyCrit =
      (fillPct !== null && fillPct >= bin.fillCriticalPct) ||
      (weightPct !== null && weightPct >= bin.weightCriticalPct);
    const anyWarn =
      !anyCrit &&
      ((fillPct !== null && fillPct >= bin.fillWarningPct) ||
        (weightPct !== null && weightPct >= bin.weightWarningPct));

    // Card glow & selection state (driven by centralized CSS variables)
    const stateClasses = [styles.card, cfg.themeClass];
    if (isSelected) stateClasses.push(styles.cardActive);
    if (isLidOpen) stateClasses.push(styles.cardOpening);
    if (!isSelected && anyCrit) stateClasses.push(styles.cardCrit);
    else if (!isSelected && anyWarn) stateClasses.push(styles.cardWarn);
    root.className = stateClasses.join(' ');

    binLidEl.className = `${styles.binLid} ${isLidOpen ? styles.binLidOpen : ''}`.trim();

    // Left: Fill Level %
    if (fillPct !== null) {
      const isCrit = fillPct >= bin.fillCriticalPct;
      const isWarn = !isCrit && fillPct >= bin.fillWarningPct;
      fillPctEl.textContent = `${fillPct}%`;
      fillPctEl.className = `${styles.metricPct} ${isCrit ? styles.metricPctCrit : isWarn ? styles.metricPctWarn : ''
        }`.trim();

      binVesselEl.className = styles.binVessel;
      binFillEl.style.transform = `scaleY(${Math.max(0, Math.min(100, fillPct)) / 100})`;
      binFillEl.className = `${styles.binFillLayer} ${isCrit ? styles.binFillCrit : isWarn ? styles.binFillWarn : ''
        }`.trim();
    } else {
      fillPctEl.textContent = '—';
      fillPctEl.className = `${styles.metricPct} ${styles.metricPctUnavailable}`;
      binVesselEl.className = `${styles.binVessel} ${styles.binVesselUnavailable}`;
      binFillEl.style.transform = 'scaleY(0)';
      binFillEl.className = styles.binFillLayer;
    }
    fillStatusEl.textContent = distCm !== null ? `${fillLabel} · ${distCm} cm` : fillLabel;

    // Right: Weight % ONLY (never kg)
    if (weightPct !== null) {
      const isCrit = weightPct >= bin.weightCriticalPct;
      const isWarn = !isCrit && weightPct >= bin.weightWarningPct;
      weightPctEl.textContent = `${weightPct}%`;
      weightPctEl.className = `${styles.metricPct} ${isCrit ? styles.metricPctCrit : isWarn ? styles.metricPctWarn : ''
        }`.trim();
    } else {
      weightPctEl.textContent = '—';
      weightPctEl.className = `${styles.metricPct} ${styles.metricPctUnavailable}`;
    }
    weightStatusEl.textContent = weightGramsText !== null ? `${weightLabel} · ${weightGramsText}` : weightLabel;

    // Top badge
    if (isSelected) {
      topBadgeEl.className = styles.activeTag;
      topBadgeEl.textContent = isLidOpen ? 'OPEN' : 'SELECTED';
    } else if (anyCrit) {
      topBadgeEl.className = `${styles.healthTag} ${styles.healthTagCrit}`;
      topBadgeEl.textContent = 'FULL / HEAVY';
    } else if (anyWarn) {
      topBadgeEl.className = `${styles.healthTag} ${styles.healthTagWarn}`;
      topBadgeEl.textContent = 'NEAR CAPACITY';
    } else if (fillFresh || weightFresh) {
      topBadgeEl.className = `${styles.healthTag} ${styles.healthTagActive}`;
      topBadgeEl.textContent = 'ACTIVE';
    } else {
      topBadgeEl.className = styles.healthTag;
      topBadgeEl.textContent = 'STANDBY';
    }
  }

  update(initial, false, false);
  return { el: root, update };
}
