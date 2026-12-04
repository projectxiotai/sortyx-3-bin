import styles from '../styles/CameraFeed.module.css';
import { getApiBase } from '../services/api';
import { normalizeCategory, type AppState } from '../store';
import { SystemState } from '../types';

function getManualReviewBanner(state: AppState): { title: string; desc: string } | null {
  const cr = state.classificationResult;
  const isManual =
    state.systemState === SystemState.ManualReview ||
    state.uiPhase === 'MANUAL_REVIEW' ||
    cr?.requiresManualReview === true;
  if (!isManual) return null;

  if (cr?.isHazardous) {
    return {
      title: 'HAZARDOUS ITEM — MANUAL REVIEW REQUIRED',
      desc: 'Do not deposit this item in any bin. Remove safely.',
    };
  }
  const text = `${cr?.reason || ''} ${cr?.wasteName || ''}`.toLowerCase();
  if (
    text.includes('electronic') ||
    text.includes('e-waste') ||
    text.includes('battery') ||
    text.includes('circuit')
  ) {
    return {
      title: 'ELECTRONIC WASTE — MANUAL REVIEW REQUIRED',
      desc: 'Please remove the item and dispose via designated e-waste collection.',
    };
  }
  return {
    title: 'MANUAL REVIEW REQUIRED',
    desc: 'Item could not be safely sorted automatically. Please remove from camera area.',
  };
}

export function renderCameraFeed(): { el: HTMLElement; update: (state: AppState) => void } {
  const apiBase = getApiBase();
  const streamUrl = `${apiBase}/api/camera/stream`;

  const root = document.createElement('div');
  root.className = styles.wrapper;

  root.innerHTML = `
    <div class="${styles.panelHeader}">
      <div class="${styles.panelTitleGroup}">
        <span class="${styles.panelTitle}">LIVE CAMERA FEED</span>
      </div>
      <div class="${styles.headerPills}">
        <span class="${styles.badge} ${styles.badgeLive}" data-feed-badge>
          <span class="${styles.liveDot}"></span>
          <span>Live Feed</span>
        </span>
        <span class="${styles.badge} ${styles.badgeAI}" data-ai-badge>AI Ready</span>
      </div>
    </div>
    <div class="${styles.viewport}">
      <div class="${styles.feedFrame}">
        <img class="${styles.feedImage}" alt="Sortyx Live Camera Feed" data-feed-img />
        <div class="${styles.corners}" aria-hidden="true">
          <div class="${styles.corner} ${styles.cornerTL}"></div>
          <div class="${styles.corner} ${styles.cornerTR}"></div>
          <div class="${styles.corner} ${styles.cornerBL}"></div>
          <div class="${styles.corner} ${styles.cornerBR}"></div>
        </div>
      </div>
      <div class="${styles.placeholder}" data-placeholder style="display: none;">
        <div class="${styles.placeholderIcon}" aria-hidden="true">
          <svg width="48" height="48" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">
            <path d="M16.5 9.4l-9-5.19"/>
            <path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z" style="display:none"/>
            <line x1="2" y1="2" x2="22" y2="22"/>
            <path d="M7 7H4a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2h-3l-2-3h-4"/>
            <circle cx="12" cy="13" r="3"/>
          </svg>
        </div>
        <div class="${styles.placeholderTitle}" data-placeholder-title>Camera Unavailable</div>
        <div class="${styles.placeholderSub}" data-placeholder-sub>Optical feed offline — waiting for connection</div>
      </div>
      <div data-banner style="display: none;"></div>
    </div>
  `;

  const feedImg = root.querySelector('[data-feed-img]') as HTMLImageElement;
  const placeholderEl = root.querySelector('[data-placeholder]') as HTMLElement;
  const placeholderTitleEl = root.querySelector('[data-placeholder-title]') as HTMLElement;
  const placeholderSubEl = root.querySelector('[data-placeholder-sub]') as HTMLElement;
  const feedBadgeEl = root.querySelector('[data-feed-badge]') as HTMLElement;
  const aiBadgeEl = root.querySelector('[data-ai-badge]') as HTMLElement;
  const bannerEl = root.querySelector('[data-banner]') as HTMLElement;

  let streamErrored = false;
  let streamLoaded = false;
  let streamAttached = false;
  let retryTimer: ReturnType<typeof setTimeout> | null = null;
  let retryNonce = 0;

  function attachStream(forceRetry = false): void {
    if (streamAttached && !forceRetry) return;
    streamAttached = true;
    const nextUrl = forceRetry && retryNonce > 0 ? `${streamUrl}?retry=${retryNonce}` : streamUrl;
    if (feedImg.getAttribute('src') !== nextUrl) {
      feedImg.src = nextUrl;
    }
  }

  function detachStreamForIdle(): void {
    if (!streamAttached) return;
    streamAttached = false;
    streamErrored = false;
    if (retryTimer !== null) {
      clearTimeout(retryTimer);
      retryTimer = null;
    }
    feedImg.removeAttribute('src');
  }

  function scheduleStreamRetry(): void {
    if (retryTimer !== null || !streamAttached) return;
    retryTimer = setTimeout(() => {
      retryTimer = null;
      if (!streamErrored || !streamAttached) return;
      retryNonce += 1;
      attachStream(true);
    }, 5000);
  }

  feedImg.onload = () => {
    if (!streamAttached) return;
    streamErrored = false;
    streamLoaded = true;
    if (retryTimer !== null) {
      clearTimeout(retryTimer);
      retryTimer = null;
    }
    placeholderEl.style.display = 'none';
    feedImg.classList.remove(styles.feedImageHidden);
  };

  feedImg.onerror = () => {
    if (!streamAttached) return;
    streamErrored = true;
    streamLoaded = false;
    feedImg.classList.add(styles.feedImageHidden);
    placeholderEl.style.display = 'flex';
    scheduleStreamRetry();
  };

  let lastLeftKey = '';
  let lastRightKey = '';
  let lastBannerKey = '';
  let lastUnavailableKey = '';

  function update(state: AppState): void {
    // Release MJPEG network/decode load while hidden during full-screen IDLE video,
    // and keep stream strictly uninterrupted across all active kiosk transitions.
    if (state.uiPhase === 'IDLE') {
      detachStreamForIdle();
      return;
    }
    attachStream(false);

    const backendOnline = state.wsConnected || state.systemStatus.backendReachable;
    const cameraReportedDown =
      state.systemStatus.backendReachable && !state.systemStatus.cameraAvailable;
    const cameraUnavailable = streamErrored || cameraReportedDown || (!backendOnline && !streamLoaded);

    const unavailKey = `${cameraUnavailable ? '1' : '0'}|${backendOnline ? '1' : '0'}|${cameraReportedDown ? '1' : '0'}`;
    if (unavailKey !== lastUnavailableKey) {
      lastUnavailableKey = unavailKey;
      if (cameraUnavailable) {
        feedImg.classList.add(styles.feedImageHidden);
        placeholderEl.style.display = 'flex';
        placeholderTitleEl.textContent = backendOnline ? 'Camera Unavailable' : 'Camera Feed Offline';
        placeholderSubEl.textContent = backendOnline
          ? 'Checking optical camera connection...'
          : 'Waiting for backend connection...';
      } else {
        feedImg.classList.remove(styles.feedImageHidden);
        placeholderEl.style.display = 'none';
      }
    }

    const sortingActive = [
      'WASTE_DETECTED',
      'CLASSIFYING',
      'BIN_OPENING',
      'AWAITING_DEPOSIT',
      'DEPOSIT_CONFIRMED',
      'BIN_CLOSING',
    ].includes(state.uiPhase);

    const leftKey = cameraUnavailable ? 'offline' : sortingActive ? 'sorting' : 'live';
    if (leftKey !== lastLeftKey) {
      lastLeftKey = leftKey;
      if (leftKey === 'offline') {
        feedBadgeEl.className = `${styles.badge} ${styles.badgeOffline}`;
        feedBadgeEl.textContent = 'Camera Offline';
      } else if (leftKey === 'sorting') {
        feedBadgeEl.className = `${styles.badge} ${styles.badgeSorting}`;
        feedBadgeEl.innerHTML = `<span class="${styles.liveDot}"></span><span>Sorting Active</span>`;
      } else {
        feedBadgeEl.className = `${styles.badge} ${styles.badgeLive}`;
        feedBadgeEl.innerHTML = `<span class="${styles.liveDot}"></span><span>Live Feed</span>`;
      }
    }

    const quotaExceeded = Boolean(state.quotaStatus?.quotaExceeded);
    const retrySec = state.quotaStatus?.retryAfterSeconds ?? 0;
    const rightKey = quotaExceeded ? `quota|${retrySec}` : 'ai';
    if (rightKey !== lastRightKey) {
      lastRightKey = rightKey;
      if (quotaExceeded) {
        aiBadgeEl.className = `${styles.badge} ${styles.badgeQuota}`;
        aiBadgeEl.textContent = retrySec > 0 ? `AI Standby (${retrySec}s)` : 'AI Standby';
      } else {
        aiBadgeEl.className = `${styles.badge} ${styles.badgeAI}`;
        aiBadgeEl.textContent = 'AI Ready';
      }
    }

    // Contextual bottom banner
    const manualBanner = getManualReviewBanner(state);
    const targetBin =
      state.sortingProgress.targetBin ?? normalizeCategory(state.classificationResult?.category);
    const showDeposit =
      !manualBanner &&
      (state.uiPhase === 'BIN_OPENING' || state.uiPhase === 'AWAITING_DEPOSIT') &&
      targetBin !== null;

    let bannerMode = 'none';
    let bannerTitle = '';
    let bannerDesc = '';
    let bannerClass = '';

    if (manualBanner) {
      bannerMode = 'manual';
      bannerTitle = manualBanner.title;
      bannerDesc = manualBanner.desc;
      bannerClass = `${styles.overlayBanner} ${styles.bannerManualReview}`;
    } else if (showDeposit && targetBin) {
      bannerMode = `deposit|${targetBin}`;
      const binLabel =
        targetBin === 'glass_metal'
          ? 'GLASS / METAL'
          : targetBin === 'recyclable'
          ? 'RECYCLABLE'
          : 'NON-RECYCLABLE';
      const toneClass =
        targetBin === 'glass_metal'
          ? styles.bannerDepositGlassMetal
          : targetBin === 'recyclable'
          ? styles.bannerDepositRecyclable
          : styles.bannerDepositNonRecyclable;
      bannerTitle = `DEPOSIT INTO ${binLabel} BIN`;
      bannerDesc =
        state.uiPhase === 'AWAITING_DEPOSIT'
          ? 'Bin lid is open — place waste item inside'
          : 'Opening target compartment...';
      bannerClass = `${styles.overlayBanner} ${toneClass}`;
    } else if (state.depositNotice && !sortingActive) {
      bannerMode = 'deposit_notice';
      bannerTitle = state.depositNotice;
      bannerClass = `${styles.overlayBanner} ${styles.bannerReposition}`;
    } else if (state.repositionMessage && !sortingActive) {
      bannerMode = `repo|${state.repositionMessage}`;
      bannerTitle = state.repositionMessage;
      bannerClass = `${styles.overlayBanner} ${styles.bannerReposition}`;
    } else if (!cameraUnavailable && (state.uiPhase === 'ACTIVE' || state.uiPhase === 'APPROACH_DETECTED')) {
      bannerMode = 'ready';
      bannerTitle = 'Hold waste item steadily in front of camera';
      bannerClass = `${styles.overlayBanner} ${styles.bannerGuidance}`;
    }

    const bKey = `${bannerMode}|${bannerTitle}|${bannerDesc}`;
    if (bKey !== lastBannerKey) {
      lastBannerKey = bKey;
      if (bannerMode === 'none') {
        bannerEl.style.display = 'none';
        bannerEl.className = '';
        bannerEl.innerHTML = '';
      } else if (bannerDesc) {
        bannerEl.className = bannerClass;
        bannerEl.style.display = 'flex';
        bannerEl.style.flexDirection = 'column';
        bannerEl.style.gap = '2px';
        bannerEl.innerHTML = `<span class="${styles.bannerTitle}"></span><span class="${styles.bannerSub}"></span>`;
        (bannerEl.children[0] as HTMLElement).textContent = bannerTitle;
        (bannerEl.children[1] as HTMLElement).textContent = bannerDesc;
      } else {
        bannerEl.className = bannerClass;
        bannerEl.style.display = 'flex';
        bannerEl.style.flexDirection = 'row';
        bannerEl.textContent = bannerTitle;
      }
    }
  }

  return { el: root, update };
}
