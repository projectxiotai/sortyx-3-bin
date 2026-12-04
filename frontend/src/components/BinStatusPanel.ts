import styles from '../styles/BinStatus.module.css';
import { normalizeCategory, type AppState } from '../store';
import { renderBinStatusCard } from './BinStatusCard';

export function renderBinStatusPanel(): { el: HTMLElement; update: (state: AppState) => void } {
  const root = document.createElement('div');
  root.className = styles.panel;

  root.innerHTML = `
    <div class="${styles.panelHeader}">
      <div class="${styles.panelTitleGroup}">
        <span class="${styles.panelIcon}" aria-hidden="true">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M3 6h18"/>
            <path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/>
            <path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>
          </svg>
        </span>
        <span class="${styles.panelTitle}">BIN MONITORING</span>
      </div>
    </div>
    <div class="${styles.grid}" data-bin-grid></div>
  `;

  const gridEl = root.querySelector('[data-bin-grid]') as HTMLElement;
  let cards: ReturnType<typeof renderBinStatusCard>[] = [];

  function update(state: AppState): void {
    const bins = state.binStatuses.slice(0, 4);
    if (cards.length !== bins.length) {
      gridEl.innerHTML = '';
      cards = bins.map((bin) => {
        const card = renderBinStatusCard(bin);
        gridEl.appendChild(card.el);
        return card;
      });
    }

    const activeBin =
      state.sortingProgress.targetBin ?? normalizeCategory(state.classificationResult?.category);
    const sortingPhaseActive = [
      'BIN_OPENING',
      'AWAITING_DEPOSIT',
      'DEPOSIT_CONFIRMED',
      'BIN_CLOSING',
    ].includes(state.uiPhase);
    const lidOpenPhase =
      state.uiPhase === 'BIN_OPENING' || state.uiPhase === 'AWAITING_DEPOSIT';

    bins.forEach((bin, i) => {
      const isSelected = sortingPhaseActive && activeBin === bin.category;
      const isLidOpen = isSelected && lidOpenPhase;
      cards[i].update(bin, isSelected, isLidOpen);
    });
  }

  return { el: root, update };
}
