import compStyles from '../styles/components.module.css';
import type { AppState } from '../store';

export function renderManualReviewAlert(): { el: HTMLElement; update: (state: AppState) => void } {
  const root = document.createElement('div');
  root.className = compStyles.manualReview;
  root.setAttribute('role', 'alert');

  const header = document.createElement('div');
  header.className = compStyles.manualReviewHeader;
  header.innerHTML = `<span class="${compStyles.manualReviewIcon}" aria-hidden="true">!</span><span>Manual Review Required</span>`;

  const body = document.createElement('div');
  body.className = compStyles.manualReviewBody;

  const instruction = document.createElement('div');
  instruction.className = compStyles.manualReviewInstruction;
  instruction.textContent = 'Please remove the object and sort it manually.';

  root.append(header, body, instruction);

  function update(state: AppState): void {
    const result = state.classificationResult;
    const reason = result?.reason || 'The system could not confidently classify this item.';
    body.textContent = reason;
    if (result?.isHazardous) {
      const strong = document.createElement('strong');
      strong.textContent = ' Hazardous material detected — do not deposit.';
      body.appendChild(strong);
    }
  }

  return { el: root, update };
}
