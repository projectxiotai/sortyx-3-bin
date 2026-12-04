import styles from '../styles/DetectedWaste.module.css';
import { normalizeCategory, type AppState } from '../store';
import type { DepositVerificationStatus, WasteCategory } from '../types';

export interface ProcessStageDef {
  num: string;
  key: 'objectDetected' | 'classified' | 'binOpening' | 'waitingForDeposit' | 'closingBin';
  title: string;
  description: string;
}

export const PROCESS_STAGES: ProcessStageDef[] = [
  {
    num: '01',
    key: 'objectDetected',
    title: 'WASTE DETECTED',
    description: 'Camera detects an item.',
  },
  {
    num: '02',
    key: 'classified',
    title: 'AI CLASSIFICATION',
    description: 'Item identified and category assigned.',
  },
  {
    num: '03',
    key: 'binOpening',
    title: 'BIN OPENING',
    description: 'Correct compartment opens.',
  },
  {
    num: '04',
    key: 'waitingForDeposit',
    title: 'DEPOSIT CONFIRMATION',
    description: 'System verifies the deposit.',
  },
  {
    num: '05',
    key: 'closingBin',
    title: 'BIN CLOSING',
    description: 'Compartment returns to closed position.',
  },
];

function getBinAccentColor(bin: WasteCategory | null): string {
  switch (bin) {
    case 'glass_metal':
      return 'var(--bin-glass-bright, #3b82f6)';
    case 'recyclable':
      return 'var(--bin-recyclable-bright, #22c55e)';
    case 'non_recyclable':
      return 'var(--bin-non-recyclable-bright, #94a3b8)';
    default:
      return 'var(--color-primary, #1d4ed8)';
  }
}

function formatBinLabel(bin: WasteCategory | null): string {
  switch (bin) {
    case 'glass_metal':
      return 'Glass / Metal';
    case 'recyclable':
      return 'Recyclable';
    case 'non_recyclable':
      return 'Non-Recyclable';
    default:
      return 'Target';
  }
}

function renderStageIllustration(
  stageIndex: number,
  targetBin: WasteCategory | null,
  depositStatus: DepositVerificationStatus,
  uiPhase: AppState['uiPhase'],
): string {
  const accent = getBinAccentColor(targetBin);

  if (uiPhase === 'MANUAL_REVIEW') {
    return `
      <svg width="46" height="46" viewBox="0 0 48 48" fill="none" stroke="#d97706" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
        <path d="M24 6L4 40h40L24 6z" fill="#fef3c7" />
        <line x1="24" y1="18" x2="24" y2="28" />
        <circle cx="24" cy="34" r="1.5" fill="#d97706" />
      </svg>
    `;
  }

  if (uiPhase === 'ERROR') {
    return `
      <svg width="46" height="46" viewBox="0 0 48 48" fill="none" stroke="#dc2626" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
        <circle cx="24" cy="24" r="18" fill="#fee2e2" />
        <line x1="17" y1="17" x2="31" y2="31" />
        <line x1="31" y1="17" x2="17" y2="31" />
      </svg>
    `;
  }

  switch (stageIndex) {
    case 0: // STAGE 01: WASTE DETECTED — Camera scan frame
      return `
        <svg width="48" height="48" viewBox="0 0 48 48" fill="none">
          <path d="M8 15V9h6M40 15V9h-6M8 33v6h6M40 33v6h-6" stroke="#1d4ed8" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/>
          <rect x="17" y="17" width="14" height="14" rx="3" fill="#eff6ff" stroke="#1d4ed8" stroke-width="2"/>
          <line class="${styles.scanBeam}" x1="10" y1="24" x2="38" y2="24" stroke="#2563eb" stroke-width="2.5" stroke-linecap="round"/>
        </svg>
      `;

    case 1: // STAGE 02: AI CLASSIFICATION — Neural classification pulse
      return `
        <svg width="48" height="48" viewBox="0 0 48 48" fill="none">
          <circle cx="24" cy="24" r="15" stroke="#1d4ed8" stroke-width="2" stroke-dasharray="4 3" class="${styles.aiNodePulse}"/>
          <path d="M24 12l2.8 7.2L34 22l-7.2 2.8L24 32l-2.8-7.2L14 22l7.2-2.8L24 12z" fill="#eff6ff" stroke="#1d4ed8" stroke-width="2" stroke-linejoin="round"/>
          <circle cx="11" cy="14" r="2.2" fill="#2563eb" class="${styles.aiNodePulse}"/>
          <circle cx="37" cy="34" r="2.2" fill="#2563eb" class="${styles.aiNodePulse}"/>
        </svg>
      `;

    case 2: // STAGE 03: BIN OPENING — Hinged lid opening on target bin
      return `
        <svg width="48" height="48" viewBox="0 0 48 48" fill="none">
          <rect x="14" y="23" width="20" height="18" rx="3" fill="${accent}" fill-opacity="0.16" stroke="${accent}" stroke-width="2.4"/>
          <line x1="20" y1="28" x2="20" y2="36" stroke="${accent}" stroke-width="2" stroke-linecap="round"/>
          <line x1="24" y1="28" x2="24" y2="36" stroke="${accent}" stroke-width="2" stroke-linecap="round"/>
          <line x1="28" y1="28" x2="28" y2="36" stroke="${accent}" stroke-width="2" stroke-linecap="round"/>
          <g class="${styles.lidHingeOpen}">
            <line x1="12" y1="21" x2="36" y2="21" stroke="${accent}" stroke-width="3" stroke-linecap="round"/>
            <path d="M20 21v-3h8v3" stroke="${accent}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>
          </g>
        </svg>
      `;

    case 3: // STAGE 04: DEPOSIT CONFIRMATION — Item dropping + verification
      if (depositStatus === 'confirmed') {
        return `
          <svg width="48" height="48" viewBox="0 0 48 48" fill="none">
            <rect x="14" y="22" width="20" height="18" rx="3" fill="#dcfce7" stroke="#16a34a" stroke-width="2.4"/>
            <path d="M19 31l3.5 3.5L29 27" stroke="#16a34a" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"/>
            <line x1="12" y1="20" x2="36" y2="20" stroke="#16a34a" stroke-width="2.6" stroke-linecap="round"/>
          </svg>
        `;
      }
      if (depositStatus === 'unconfirmed' || depositStatus === 'unavailable') {
        return `
          <svg width="48" height="48" viewBox="0 0 48 48" fill="none">
            <rect x="14" y="22" width="20" height="18" rx="3" fill="#fef3c7" stroke="#d97706" stroke-width="2.4"/>
            <line x1="24" y1="26" x2="24" y2="32" stroke="#d97706" stroke-width="2.6" stroke-linecap="round"/>
            <circle cx="24" cy="36" r="1.5" fill="#d97706"/>
          </svg>
        `;
      }
      return `
        <svg width="48" height="48" viewBox="0 0 48 48" fill="none">
          <rect x="14" y="25" width="20" height="16" rx="3" fill="${accent}" fill-opacity="0.16" stroke="${accent}" stroke-width="2.4"/>
          <g class="${styles.itemDropAnim}">
            <rect x="20" y="9" width="8" height="8" rx="2" fill="${accent}"/>
            <path d="M24 19v4m-3-2l3 3 3-3" stroke="${accent}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
          </g>
        </svg>
      `;

    case 4: // STAGE 05: BIN CLOSING — Hinged lid closing onto target bin
      return `
        <svg width="48" height="48" viewBox="0 0 48 48" fill="none">
          <rect x="14" y="23" width="20" height="18" rx="3" fill="${accent}" fill-opacity="0.16" stroke="${accent}" stroke-width="2.4"/>
          <g class="${styles.lidHingeClose}">
            <line x1="12" y1="21" x2="36" y2="21" stroke="${accent}" stroke-width="3" stroke-linecap="round"/>
            <path d="M20 21v-3h8v3" stroke="${accent}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>
          </g>
        </svg>
      `;

    default: // Standby / Active Ready
      return `
        <svg width="46" height="46" viewBox="0 0 48 48" fill="none" stroke="#64748b" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
          <circle cx="24" cy="24" r="16" stroke-dasharray="4 4"/>
          <rect x="18" y="18" width="12" height="12" rx="2.5" stroke="#1d4ed8"/>
        </svg>
      `;
  }
}

export function getActiveStageIndex(state: AppState): number {
  switch (state.uiPhase) {
    case 'WASTE_DETECTED':
      return 0;
    case 'CLASSIFYING':
      return 1;
    case 'BIN_OPENING':
      return 2;
    case 'AWAITING_DEPOSIT':
    case 'DEPOSIT_CONFIRMED':
      return 3;
    case 'BIN_CLOSING':
    case 'COMPLETED':
      return 4;
    default:
      return -1;
  }
}

export function renderSortingProgress(): { el: HTMLElement; update: (state: AppState) => void } {
  const root = document.createElement('section');
  root.className = styles.processCard;

  root.innerHTML = `
    <div class="${styles.sectionHeader}">
      <div class="${styles.sectionTitleGroup}">
        <span class="${styles.sectionIcon}" aria-hidden="true">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
            <polyline points="22 12 18 12 15 21 9 3 6 12 2 12" />
          </svg>
        </span>
        <span class="${styles.sectionTitle}">SORTING PROCESS</span>
      </div>
      <span class="${styles.processStatusPill}" data-process-pill>STANDBY</span>
    </div>
    <div class="${styles.heroBox}" data-hero-box>
      <div class="${styles.heroVisual}" data-hero-visual aria-hidden="true"></div>
      <div class="${styles.heroText}">
        <span class="${styles.heroStageNum}" data-hero-num>READY</span>
        <span class="${styles.heroStageTitle}" data-hero-title>PRESENT WASTE ITEM</span>
        <span class="${styles.heroStageDesc}" data-hero-desc>Hold an item in front of the camera to begin sorting.</span>
        <span class="${styles.heroSubState}" data-hero-sub style="display: none;"></span>
      </div>
    </div>
    <div class="${styles.tracker}" data-tracker></div>
  `;

  const pillEl = root.querySelector('[data-process-pill]') as HTMLElement;
  const heroVisualEl = root.querySelector('[data-hero-visual]') as HTMLElement;
  const heroNumEl = root.querySelector('[data-hero-num]') as HTMLElement;
  const heroTitleEl = root.querySelector('[data-hero-title]') as HTMLElement;
  const heroDescEl = root.querySelector('[data-hero-desc]') as HTMLElement;
  const heroSubEl = root.querySelector('[data-hero-sub]') as HTMLElement;
  const trackerEl = root.querySelector('[data-tracker]') as HTMLElement;

  const stepNodes = PROCESS_STAGES.map((stage) => {
    const row = document.createElement('div');
    row.className = styles.stepRow;

    const circle = document.createElement('div');
    circle.className = `${styles.stepCircle} ${styles.circlePending}`;
    circle.textContent = stage.num;

    const meta = document.createElement('div');
    meta.className = styles.stepMeta;

    const label = document.createElement('span');
    label.className = styles.stepLabel;
    label.textContent = stage.title;

    const tag = document.createElement('span');
    tag.className = styles.stepTag;

    meta.append(label, tag);
    row.append(circle, meta);
    trackerEl.appendChild(row);
    return { row, circle, label, tag, stage };
  });

  let lastKey = '';

  function update(state: AppState): void {
    const activeIdx = getActiveStageIndex(state);
    const p = state.sortingProgress;
    const targetBin = p.targetBin ?? normalizeCategory(state.classificationResult?.category);
    const depositStatus = p.depositStatus;

    const key = [
      state.uiPhase,
      activeIdx,
      targetBin || '',
      depositStatus,
      p.cycleClosed ? '1' : '0',
      state.errorMessage || '',
    ].join('|');
    if (key === lastKey) return;
    lastKey = key;

    // 1. Update status pill
    if (state.uiPhase === 'ERROR') {
      pillEl.className = `${styles.processStatusPill} ${styles.processStatusErr}`;
      pillEl.textContent = 'ERROR';
    } else if (state.uiPhase === 'MANUAL_REVIEW') {
      pillEl.className = `${styles.processStatusPill} ${styles.processStatusWarn}`;
      pillEl.textContent = 'MANUAL REVIEW';
    } else if (activeIdx >= 0) {
      if (depositStatus === 'unconfirmed' && activeIdx >= 3) {
        pillEl.className = `${styles.processStatusPill} ${styles.processStatusWarn}`;
        pillEl.textContent = 'UNCONFIRMED';
      } else {
        pillEl.className = `${styles.processStatusPill} ${styles.processStatusActive}`;
        pillEl.textContent = `STAGE 0${activeIdx + 1} / 05`;
      }
    } else {
      pillEl.className = styles.processStatusPill;
      pillEl.textContent = 'STANDBY';
    }

    // 2. Update Hero Visual + Title + Description
    heroVisualEl.innerHTML = renderStageIllustration(activeIdx, targetBin, depositStatus, state.uiPhase);

    heroSubEl.style.display = 'none';
    heroSubEl.className = styles.heroSubState;

    if (state.uiPhase === 'MANUAL_REVIEW') {
      heroNumEl.textContent = 'SAFETY HOLD';
      heroTitleEl.textContent = 'MANUAL REVIEW REQUIRED';
      heroDescEl.textContent = 'Compartments remain locked. Remove item for manual sorting.';
    } else if (state.uiPhase === 'ERROR') {
      heroNumEl.textContent = 'SYSTEM HALT';
      heroTitleEl.textContent = 'SORTING INTERRUPTED';
      heroDescEl.textContent = state.errorMessage || 'Hardware or classification fault detected.';
    } else if (activeIdx >= 0) {
      const stage = PROCESS_STAGES[activeIdx];
      heroNumEl.textContent = `STAGE ${stage.num}`;
      heroTitleEl.textContent = stage.title;
      heroDescEl.textContent =
        activeIdx === 2 && targetBin
          ? `${formatBinLabel(targetBin)} compartment opens.`
          : stage.description;

      if (activeIdx === 3) {
        heroSubEl.style.display = '';
        if (depositStatus === 'confirmed') {
          heroSubEl.className = `${styles.heroSubState} ${styles.subStateConfirmed}`;
          heroSubEl.textContent = 'Deposit Confirmed';
        } else if (depositStatus === 'unconfirmed') {
          heroSubEl.className = `${styles.heroSubState} ${styles.subStateWarn}`;
          heroSubEl.textContent = 'Warning: Deposit Unconfirmed';
        } else if (depositStatus === 'unavailable') {
          heroSubEl.className = `${styles.heroSubState} ${styles.subStateWarn}`;
          heroSubEl.textContent = 'Sensor Unavailable — Unverified';
        } else {
          heroSubEl.textContent = 'Awaiting item drop...';
        }
      } else if (activeIdx === 4) {
        heroSubEl.style.display = '';
        if (depositStatus === 'unconfirmed') {
          heroSubEl.className = `${styles.heroSubState} ${styles.subStateWarn}`;
          heroSubEl.textContent = 'Closed — Deposit Was Unconfirmed';
        } else if (depositStatus === 'unavailable') {
          heroSubEl.className = `${styles.heroSubState} ${styles.subStateWarn}`;
          heroSubEl.textContent = 'Closed — Verification Unavailable';
        } else if (p.cycleClosed) {
          heroSubEl.className = `${styles.heroSubState} ${styles.subStateConfirmed}`;
          heroSubEl.textContent = 'Closed & Verified';
        }
      }
    } else {
      heroNumEl.textContent = 'READY';
      heroTitleEl.textContent = 'PRESENT WASTE ITEM';
      heroDescEl.textContent = 'Hold item steadily in front of camera to begin.';
    }

    // 3. Update 5-Stage Tracker
    const checkSvg = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12" /></svg>`;

    stepNodes.forEach(({ row, circle, label, tag, stage }, i) => {
      const isDepositStage = i === 3;
      const isActive = activeIdx === i && !p.cycleClosed;
      const isPast = activeIdx > i || (i === 4 && p.cycleClosed);
      const depositFailedOrMissing =
        isDepositStage &&
        isPast &&
        (depositStatus === 'unconfirmed' || depositStatus === 'unavailable');

      row.className = styles.stepRow;
      circle.style.background = '';

      if (state.uiPhase === 'ERROR' && activeIdx === i) {
        row.className = `${styles.stepRow} ${styles.stepRowWarning}`;
        circle.className = `${styles.stepCircle} ${styles.circleErr}`;
        circle.textContent = '!';
        label.className = `${styles.stepLabel} ${styles.stepLabelActive}`;
        tag.textContent = 'Error';
      } else if (depositFailedOrMissing) {
        row.className = `${styles.stepRow} ${styles.stepRowWarning}`;
        circle.className = `${styles.stepCircle} ${styles.circleWarn}`;
        circle.textContent = '!';
        label.className = `${styles.stepLabel} ${styles.stepLabelActive}`;
        tag.textContent = depositStatus === 'unconfirmed' ? 'Unconfirmed' : 'Unavailable';
      } else if (isPast) {
        circle.className = `${styles.stepCircle} ${styles.circleDone}`;
        circle.innerHTML = checkSvg;
        label.className = `${styles.stepLabel} ${styles.stepLabelDone}`;
        tag.textContent = i === 2 && targetBin ? formatBinLabel(targetBin) : 'Done';
      } else if (isActive) {
        row.className = `${styles.stepRow} ${styles.stepRowActive}`;
        circle.className = `${styles.stepCircle} ${styles.circleActive}`;
        if (i === 2 && targetBin) {
          circle.style.background = getBinAccentColor(targetBin);
        }
        circle.textContent = stage.num;
        label.className = `${styles.stepLabel} ${styles.stepLabelActive}`;
        tag.textContent = i === 2 && targetBin ? formatBinLabel(targetBin) : 'Active';
      } else {
        circle.className = `${styles.stepCircle} ${styles.circlePending}`;
        circle.textContent = stage.num;
        label.className = styles.stepLabel;
        tag.textContent = '';
      }
    });
  }

  return { el: root, update };
}
