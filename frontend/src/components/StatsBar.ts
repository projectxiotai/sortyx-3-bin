import styles from '../styles/StatsBar.module.css';
import type { AppState } from '../store';

export function renderStatsBar(): { el: HTMLElement; update: (state: AppState) => void } {
  const root = document.createElement('div');
  root.className = styles.panel;

  root.innerHTML = `
    <div class="${styles.panelHeader}">
      <div class="${styles.panelTitleGroup}">
        <span class="${styles.panelIcon}" aria-hidden="true">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
            <line x1="18" y1="20" x2="18" y2="10" />
            <line x1="12" y1="20" x2="12" y2="4" />
            <line x1="6" y1="20" x2="6" y2="14" />
          </svg>
        </span>
        <span class="${styles.panelTitle}">DAILY STATISTICS</span>
      </div>
    </div>
    <div class="${styles.cards}">
      <div class="${styles.metricCard} ${styles.metricTotal}">
        <span class="${styles.metricLabel}">ITEMS SORTED</span>
        <span class="${styles.metricValue}" data-stat="total">...</span>
      </div>
      <div class="${styles.metricCard} ${styles.metricGlassMetal}">
        <span class="${styles.metricLabel}">GLASS / METAL</span>
        <span class="${styles.metricValue}" data-stat="glassMetal">...</span>
      </div>
      <div class="${styles.metricCard} ${styles.metricRecyclable}">
        <span class="${styles.metricLabel}">RECYCLABLE</span>
        <span class="${styles.metricValue}" data-stat="recyclable">...</span>
      </div>
      <div class="${styles.metricCard} ${styles.metricNonRecyclable}">
        <span class="${styles.metricLabel}">NON-RECYCLABLE</span>
        <span class="${styles.metricValue}" data-stat="nonRecyclable">...</span>
      </div>
    </div>
    <div class="${styles.footerNote}" data-stats-footer>Current day (IST) · Confirmed deposits</div>
  `;

  const totalEl = root.querySelector('[data-stat="total"]') as HTMLElement;
  const gmEl = root.querySelector('[data-stat="glassMetal"]') as HTMLElement;
  const recEl = root.querySelector('[data-stat="recyclable"]') as HTMLElement;
  const nrEl = root.querySelector('[data-stat="nonRecyclable"]') as HTMLElement;
  const footerEl = root.querySelector('[data-stats-footer]') as HTMLElement;

  let lastKey = '';

  function update(state: AppState): void {
    const s = state.dailyStats;
    const isOffline = !state.wsConnected && !state.systemStatus.backendReachable;
    const mode = s.loading
      ? 'loading'
      : !s.available
      ? 'unavailable'
      : isOffline
      ? 'stale'
      : 'live';

    const key = `${mode}|${s.totalItems}|${s.glassMetal}|${s.recyclable}|${s.nonRecyclable}`;
    if (key === lastKey) return;
    lastKey = key;

    if (mode === 'loading') {
      [totalEl, gmEl, recEl, nrEl].forEach((el) => {
        el.textContent = '...';
        el.classList.add(styles.metricUnavailable);
      });
      footerEl.textContent = 'Syncing daily totals...';
      return;
    }

    if (mode === 'unavailable') {
      [totalEl, gmEl, recEl, nrEl].forEach((el) => {
        el.textContent = '—';
        el.classList.add(styles.metricUnavailable);
      });
      footerEl.textContent = 'Backend unreachable';
      return;
    }

    [totalEl, gmEl, recEl, nrEl].forEach((el) => el.classList.remove(styles.metricUnavailable));
    totalEl.textContent = String(s.totalItems);
    gmEl.textContent = String(s.glassMetal);
    recEl.textContent = String(s.recyclable);
    nrEl.textContent = String(s.nonRecyclable);

    if (mode === 'stale') {
      footerEl.textContent = 'Offline — showing last synced totals';
    } else {
      footerEl.textContent = 'Confirmed deposits';
    }
  }

  return { el: root, update };
}
