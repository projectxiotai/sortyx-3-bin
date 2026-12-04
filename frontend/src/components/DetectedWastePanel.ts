import styles from '../styles/DetectedWaste.module.css';
import type { AppState } from '../store';
import { renderSortingProgress } from './SortingProgress';
import { renderManualReviewAlert } from './ManualReviewAlert';
import { renderErrorDisplay } from './ErrorDisplay';

function formatCategoryLabel(category?: string | null, isHazardous?: boolean, isManual?: boolean): string {
  if (isHazardous) return 'Hazardous (Manual Disposal)';
  if (!category) return isManual ? 'Manual Review' : 'Identifying...';
  switch (category) {
    case 'glass_metal':
      return 'Glass / Metal';
    case 'recyclable':
      return 'Recyclable';
    case 'non_recyclable':
      return 'Non-Recyclable';
    default:
      return category;
  }
}

function getCategoryBadgeClass(category?: string | null, isHazardous?: boolean, isManual?: boolean): string {
  if (isHazardous) return styles.badgeHazardous;
  if (!category) return isManual ? styles.badgeManualReview : styles.badgePending;
  switch (category) {
    case 'glass_metal':
      return styles.badgeGlassMetal;
    case 'recyclable':
      return styles.badgeRecyclable;
    case 'non_recyclable':
      return styles.badgeNonRecyclable;
    default:
      return styles.badgePending;
  }
}

export function renderDetectedWastePanel(): { el: HTMLElement; update: (state: AppState) => void } {
  const root = document.createElement('div');
  root.className = styles.panel;

  const wasteCard = document.createElement('section');
  wasteCard.className = styles.wasteCard;
  wasteCard.innerHTML = `
    <div class="${styles.sectionHeader}">
      <div class="${styles.sectionTitleGroup}">
        <span class="${styles.sectionIcon}" aria-hidden="true">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
            <circle cx="11" cy="11" r="8" />
            <line x1="21" y1="21" x2="16.65" y2="16.65" />
          </svg>
        </span>
        <span class="${styles.sectionTitle}">DETECTED WASTE</span>
      </div>
      <span class="${styles.confidenceTag}" data-confidence style="display: none;"></span>
    </div>
    <div class="${styles.wasteBody}">
      <div class="${styles.thumbWrap}" data-thumb-wrap style="display: none;">
        <img class="${styles.thumbImg}" data-thumb-img alt="Captured waste preview" />
      </div>
      <div class="${styles.wasteFields}">
        <div class="${styles.fieldRow}">
          <span class="${styles.fieldLabel}">Name:</span>
          <span class="${styles.fieldValue}" data-waste-name>Waiting for item...</span>
        </div>
        <div class="${styles.fieldRow}">
          <span class="${styles.fieldLabel}">Category:</span>
          <span data-waste-category>—</span>
        </div>
      </div>
    </div>
    <div data-alerts></div>
  `;

  const confEl = wasteCard.querySelector('[data-confidence]') as HTMLElement;
  const thumbWrap = wasteCard.querySelector('[data-thumb-wrap]') as HTMLElement;
  const thumbImg = wasteCard.querySelector('[data-thumb-img]') as HTMLImageElement;
  const nameEl = wasteCard.querySelector('[data-waste-name]') as HTMLElement;
  const categoryEl = wasteCard.querySelector('[data-waste-category]') as HTMLElement;
  const alertsEl = wasteCard.querySelector('[data-alerts]') as HTMLElement;

  const progress = renderSortingProgress();
  const manualReview = renderManualReviewAlert();
  const errorCard = renderErrorDisplay();

  root.append(wasteCard, progress.el);

  let lastKey = '';

  function update(state: AppState): void {
    progress.update(state);

    const cr = state.classificationResult;
    const isError = state.uiPhase === 'ERROR';
    const isManualReview = state.uiPhase === 'MANUAL_REVIEW';
    const isAnalyzing = state.uiPhase === 'WASTE_DETECTED' || state.uiPhase === 'CLASSIFYING';
    const imgUrl = state.frozenImageUrl || cr?.imageUrl || '';

    const key = [
      state.uiPhase,
      cr?.wasteName || '',
      cr?.category || '',
      cr?.confidence ?? '',
      cr?.isHazardous ? '1' : '0',
      cr?.requiresManualReview ? '1' : '0',
      cr?.reason || '',
      imgUrl,
      state.errorMessage || '',
      state.classificationWarning || '',
      state.quotaStatus.quotaExceeded ? '1' : '0',
      state.quotaStatus.message || '',
      state.quotaStatus.retryAfterSeconds ?? 0,
    ].join('|');

    if (key === lastKey) return;
    lastKey = key;

    // Thumbnail (shown only during active detection/sorting)
    if (imgUrl) {
      thumbWrap.style.display = 'flex';
      if (thumbImg.getAttribute('src') !== imgUrl) thumbImg.src = imgUrl;
    } else {
      thumbWrap.style.display = 'none';
      thumbImg.removeAttribute('src');
    }

    // Confidence tag
    if (cr && cr.confidence > 0) {
      const pct = Math.round(cr.confidence <= 1 ? cr.confidence * 100 : cr.confidence);
      confEl.textContent = `${pct}% match`;
      confEl.style.display = '';
    } else {
      confEl.style.display = 'none';
    }

    // Name & Category fields
    if (cr) {
      nameEl.textContent = cr.wasteName;
      nameEl.className = styles.fieldValue;
      const catLabel = formatCategoryLabel(cr.category, cr.isHazardous, cr.requiresManualReview);
      const badgeCls = getCategoryBadgeClass(cr.category, cr.isHazardous, cr.requiresManualReview);
      categoryEl.className = `${styles.categoryBadge} ${badgeCls}`;
      categoryEl.textContent = catLabel;
    } else if (isAnalyzing) {
      nameEl.textContent = state.uiPhase === 'CLASSIFYING' ? 'Analyzing item...' : 'Item captured';
      nameEl.className = `${styles.fieldValue} ${styles.fieldValueMuted}`;
      categoryEl.className = `${styles.categoryBadge} ${styles.badgePending}`;
      categoryEl.textContent = 'AI Classifying';
    } else if (isError) {
      nameEl.textContent = 'Classification / Hardware Error';
      nameEl.className = `${styles.fieldValue} ${styles.fieldValueMuted}`;
      categoryEl.className = `${styles.categoryBadge} ${styles.badgeHazardous}`;
      categoryEl.textContent = 'Action Halted';
    } else {
      nameEl.textContent = 'Waiting for item...';
      nameEl.className = `${styles.fieldValue} ${styles.fieldValueMuted}`;
      categoryEl.className = '';
      categoryEl.textContent = '—';
    }

    // Alerts area
    alertsEl.innerHTML = '';
    if (isError) {
      errorCard.updateMessage(state.errorMessage);
      alertsEl.appendChild(errorCard.el);
    } else if (isManualReview) {
      manualReview.update(state);
      alertsEl.appendChild(manualReview.el);
    }

    if (state.quotaStatus.quotaExceeded) {
      const q = document.createElement('div');
      q.className = styles.quotaNotice;
      const retry = state.quotaStatus.retryAfterSeconds > 0 ? ` (${state.quotaStatus.retryAfterSeconds}s)` : '';
      q.textContent = `${state.quotaStatus.message || 'AI Quota Standby'}${retry}`;
      alertsEl.appendChild(q);
    } else if (!isError && state.classificationWarning) {
      const w = document.createElement('div');
      w.className = styles.quotaNotice;
      w.textContent = state.classificationWarning;
      alertsEl.appendChild(w);
    }
  }

  return { el: root, update };
}
