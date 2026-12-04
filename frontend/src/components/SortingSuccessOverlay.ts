import styles from '../styles/SortingSuccessOverlay.module.css';
import { dispatch, subscribe, getState } from '../store';
import { announceCompletion, getNextCompletionMessage } from '../services/voice';

export function initSortingSuccessOverlay(): void {
  let mounted: HTMLElement | null = null;
  let fadeTimer: ReturnType<typeof setTimeout> | null = null;
  let clearTimer: ReturnType<typeof setTimeout> | null = null;
  let currentTxNumber = 0;

  function unmount() {
    if (fadeTimer) clearTimeout(fadeTimer);
    if (clearTimer) clearTimeout(clearTimer);
    fadeTimer = null;
    clearTimer = null;
    if (mounted) {
      mounted.remove();
      mounted = null;
    }
  }

  function mount() {
    if (mounted) return;

    currentTxNumber += 1;
    const thisTx = currentTxNumber;

    // Select the completion message for this confirmed deposit transaction
    const message = getNextCompletionMessage();

    const overlay = document.createElement('div');
    overlay.className = styles.overlay;
    overlay.setAttribute('role', 'alert');
    overlay.setAttribute('aria-live', 'assertive');

    // ONLY green checkmark and the selected environmental message underneath it
    overlay.innerHTML = `
      <div class="${styles.card}">
        <div class="${styles.iconCircle}">
          <svg class="${styles.checkIcon}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round">
            <polyline points="20 6 9 17 4 12" />
          </svg>
        </div>
        <p class="${styles.environmentalMessage}">${message.displayText}</p>
      </div>
    `;

    document.body.appendChild(overlay);
    mounted = overlay;

    // Speak the matching voice text and wait for onend before transitioning
    announceCompletion(
      message,
      () => {
        // Guard against race conditions if unmounted or replaced by a new transaction
        if (!mounted || currentTxNumber !== thisTx) return;

        // Animate fade-out after speech completes
        overlay.className = `${styles.overlay} ${styles.overlayFadingOut}`;
        const cardEl = overlay.firstElementChild as HTMLElement | null;
        if (cardEl) cardEl.className = `${styles.card} ${styles.cardFadingOut}`;

        clearTimer = setTimeout(() => {
          if (currentTxNumber === thisTx) {
            dispatch({ type: 'CLEAR_SORTING_SUCCESS' });
          }
        }, 300);
      },
      `completion-${thisTx}`,
    );
  }

  let prev = getState().sortingSuccess;
  subscribe(() => {
    const next = getState().sortingSuccess;
    if (next && !prev) {
      mount();
    } else if (!next && prev) {
      unmount();
    }
    prev = next;
  });
}
