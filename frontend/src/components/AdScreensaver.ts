import styles from '../styles/AdScreensaver.module.css';
import logoImg from '../assets/SortyxLogo.jpg';
import { getState, subscribe } from '../store';

export function getIdleVideoUrl(): string {
  const envUrl = (import.meta as { env?: Record<string, string> })?.env?.VITE_IDLE_VIDEO_URL;
  return typeof envUrl === 'string' && envUrl.trim() ? envUrl.trim() : '/ads/1.mp4';
}

export function initAdScreensaver(): void {
  const videoSrc = getIdleVideoUrl();
  let isVisible = false;
  let videoError = false;
  let sourceInitialized = false;

  const overlay = document.createElement('div');
  overlay.className = styles.overlay;
  overlay.setAttribute('aria-hidden', 'true');

  // Single persistent <video> element created once for Pi 5 stability
  const video = document.createElement('video');
  video.className = styles.videoElement;
  video.autoplay = true;
  video.loop = true;
  video.muted = true;
  video.defaultMuted = true;
  video.playsInline = true;
  video.controls = false;
  video.disablePictureInPicture = true;
  video.preload = 'auto';

  const fallback = document.createElement('div');
  fallback.className = styles.fallback;
  fallback.style.display = 'none';
  fallback.innerHTML = `
    <img src="${logoImg}" alt="Sortyx Logo" class="${styles.fallbackLogo}" />
    <div class="${styles.fallbackTitle}">SORTYX SMART BIN</div>
    <div class="${styles.fallbackSub}">Present waste item to the camera to begin automated sorting</div>
    <div class="${styles.fallbackStatus}" data-fallback-status>Idle video unavailable (${videoSrc})</div>
  `;

  overlay.append(video, fallback);
  document.body.appendChild(overlay);

  function ensureSourceSet(): void {
    if (sourceInitialized || videoError) return;
    sourceInitialized = true;
    video.src = videoSrc;
  }

  function showFallback(reason: string): void {
    videoError = true;
    video.style.display = 'none';
    fallback.style.display = 'flex';
    const statusEl = fallback.querySelector('[data-fallback-status]');
    if (statusEl) statusEl.textContent = reason;
  }

  function tryPlay(): void {
    if (videoError) return;
    ensureSourceSet();
    video.muted = true;
    video.defaultMuted = true;
    const playRes = video.play();
    if (playRes && typeof playRes.catch === 'function') {
      playRes.catch((err: unknown) => {
        const name = (err as { name?: string })?.name || '';
        if (name !== 'AbortError' && name !== 'NotAllowedError') {
          console.warn('[IdleVideo] Playback warning:', err);
        }
      });
    }
  }

  function setVisible(next: boolean): void {
    if (isVisible === next) return;
    isVisible = next;
    overlay.className = `${styles.overlay} ${next ? styles.visible : ''}`.trim();
    overlay.setAttribute('aria-hidden', String(!next));

    if (next) {
      tryPlay();
    } else {
      // Immediately pause without tearing down or reloading video source
      if (!video.paused) {
        try {
          video.pause();
        } catch {
          // ignore
        }
      }
    }
  }

  video.addEventListener('canplay', () => {
    if (isVisible && video.paused) {
      tryPlay();
    }
  });

  video.addEventListener('error', () => {
    if (!sourceInitialized) return;
    console.error('[IdleVideo] Failed to load or decode idle video:', videoSrc);
    showFallback(`Idle video unavailable (${videoSrc})`);
  });

  overlay.addEventListener('click', () => {
    if (isVisible && !videoError && video.paused) {
      tryPlay();
    }
  });

  function applyState(): void {
    const s = getState();
    const shouldShowIdle = s.uiPhase === 'IDLE' && !s.sortingSuccess && !s.voiceoverPlaying;
    setVisible(shouldShowIdle);
  }

  subscribe(applyState);
  applyState();
}
