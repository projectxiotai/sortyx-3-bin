import styles from '../styles/ActiveDashboard.module.css';
import { renderHeader } from '../components/Header';
import { renderStatsBar } from '../components/StatsBar';
import { renderCameraFeed } from '../components/CameraFeed';
import { renderDetectedWastePanel } from '../components/DetectedWastePanel';
import { renderBinStatusPanel } from '../components/BinStatusPanel';
import { getState, subscribe, type AppState } from '../store';

export function mountActiveDashboard(container: HTMLElement): void {
  const dashboard = document.createElement('div');
  dashboard.className = styles.dashboard;

  const headerWrap = document.createElement('div');
  headerWrap.className = styles.header;

  const left = document.createElement('aside');
  left.className = styles.left;
  left.setAttribute('aria-label', 'Daily Statistics');

  const center = document.createElement('main');
  center.className = styles.center;
  center.setAttribute('aria-label', 'Live Camera Feed');

  const right = document.createElement('aside');
  right.className = styles.right;
  right.setAttribute('aria-label', 'Detected Waste and Sorting Process');

  const bottom = document.createElement('section');
  bottom.className = styles.bottom;
  bottom.setAttribute('aria-label', 'Bin Monitoring');

  const header = renderHeader();
  const stats = renderStatsBar();
  const camera = renderCameraFeed();
  const detectedAndProcess = renderDetectedWastePanel();
  const bins = renderBinStatusPanel();

  headerWrap.appendChild(header.el);
  left.appendChild(stats.el);
  center.appendChild(camera.el);
  right.appendChild(detectedAndProcess.el);
  bottom.appendChild(bins.el);

  dashboard.append(headerWrap, left, center, right, bottom);
  container.appendChild(dashboard);

  let lastIsIdleHidden: boolean | null = null;
  let lastBlurred: boolean | null = null;

  function update(state: AppState): void {
    const isIdleHidden = state.uiPhase === 'IDLE';
    const isBlurred = state.sortingSuccess;

    if (isIdleHidden !== lastIsIdleHidden || isBlurred !== lastBlurred) {
      lastIsIdleHidden = isIdleHidden;
      lastBlurred = isBlurred;
      dashboard.className = [
        styles.dashboard,
        isIdleHidden ? styles.hiddenIdle : '',
        isBlurred ? styles.blurred : '',
      ]
        .filter(Boolean)
        .join(' ');
      dashboard.setAttribute('aria-hidden', String(isIdleHidden));
    }

    header.update(state);
    header.update(state);
    stats.update(state);
    camera.update(state);
    detectedAndProcess.update(state);
    bins.update(state);
  }

  subscribe(() => update(getState()));
  update(getState());
}
