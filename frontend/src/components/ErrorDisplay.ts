import compStyles from '../styles/components.module.css';
import { dispatch, getState } from '../store';

export function renderErrorDisplay(): { el: HTMLElement; updateMessage: (msg: string | null) => void } {
  const root = document.createElement('div');
  root.className = compStyles.errorCard;
  root.setAttribute('role', 'alert');

  root.innerHTML = `
    <div class="${compStyles.errorHeader}">
      <span class="${compStyles.errorIcon}" aria-hidden="true">!</span>
      <span>System Error</span>
    </div>
    <div class="${compStyles.errorBody}" data-error-body>
      An unexpected hardware or classification error occurred.
    </div>
    <div class="${compStyles.errorActions}">
      <button class="${compStyles.errorBtn} ${compStyles.errorBtnPrimary}" data-action="reload">Reload UI</button>
      <button class="${compStyles.errorBtn} ${compStyles.errorBtnSecondary}" data-action="reset">Clear</button>
    </div>
  `;

  const bodyEl = root.querySelector('[data-error-body]') as HTMLElement;

  root.querySelector('[data-action="reload"]')?.addEventListener('click', () => {
    window.location.reload();
  });

  root.querySelector('[data-action="reset"]')?.addEventListener('click', () => {
    if (getState().systemState === 'error') {
      dispatch({ type: 'SET_ERROR', payload: { message: '' } });
    } else {
      dispatch({ type: 'FORCE_IDLE_RESET' });
    }
  });

  function updateMessage(msg: string | null): void {
    bodyEl.textContent = msg || 'An unexpected hardware or classification error occurred.';
  }

  return { el: root, updateMessage };
}
