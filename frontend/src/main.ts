import './styles/global.css';
import { mountActiveDashboard } from './screens/ActiveDashboard';
import { initStore } from './store';
import { connectWebSocket } from './websocket';
import { initSortingSuccessOverlay } from './components/SortingSuccessOverlay';
import { initAdScreensaver } from './components/AdScreensaver';
import { unlockAudio } from './services/voice';

const root = document.getElementById('root');
if (!root) {
  throw new Error('Root element #root not found');
}

void initStore();
connectWebSocket();
initSortingSuccessOverlay();
initAdScreensaver();
mountActiveDashboard(root);

// Unlock Chromium speech autoplay gate on the first user interaction
// (required for kiosk mode where the page loads without a user gesture).
const _unlockOnce = () => {
  unlockAudio();
  document.removeEventListener('click', _unlockOnce);
  document.removeEventListener('touchstart', _unlockOnce);
};
document.addEventListener('click', _unlockOnce, { passive: true });
document.addEventListener('touchstart', _unlockOnce, { passive: true });
