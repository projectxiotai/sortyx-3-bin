/* ── Sortyx 2.0 — Centralized Priority-Aware Voice & Audio Manager ──── */
/* Coordinates all kiosk audio announcements through a single state machine:
   - Priority preemption: EMERGENCY (4) > MANUAL_REVIEW (3) > COMPLETION (2) > INSTRUCTION (1)
     Lower-priority announcements never interrupt active higher-priority speech.
   - Single persistent HTMLAudioElement reused across announcements and unlocked
     on first user interaction for Raspberry Pi Chromium reliability.
   - Automatic playback start/stall watchdogs + 3-tier transport fallback:
     1. Browser HTMLAudioElement (/audio/<clip>.mp3)
     2. Host PipeWire/PulseAudio playback (POST /api/audio/play)
     3. Browser SpeechSynthesis fallback (if available)
   - Bounded diagnostic ring buffer for audio troubleshooting. */

import type { ClassificationResult } from '../types';

/** Central collection of environmental completion messages. */
export interface CompletionMessage {
  displayText: string;
  voiceText: string;
}

export const COMPLETION_MESSAGES: CompletionMessage[] = [
  {
    displayText: 'Thank you for helping us keep the planet clean!',
    voiceText: 'Thank you for helping us keep the planet clean!',
  },
  {
    displayText: 'Small actions. Big impact. Thank you for sorting responsibly!',
    voiceText: 'Small actions make a big impact. Thank you for sorting responsibly!',
  },
  {
    displayText: 'Great job! Every correctly sorted item makes a difference.',
    voiceText: 'Great job! Every correctly sorted item makes a difference.',
  },
  {
    displayText: 'Thank you for giving this material a better future!',
    voiceText: 'Thank you for giving this material a better future!',
  },
  {
    displayText: 'One less item in the wrong bin. One step towards a greener planet!',
    voiceText: 'One less item in the wrong bin. One more step towards a greener planet!',
  },
];

/** Exact voice text -> static soothing female MP3 clip key (served from /audio/<key>.mp3). */
export const VOICE_CLIP_BY_TEXT: Record<string, string> = {
  'Please deposit in the Glass and Metal bin.': 'deposit_glass_metal',
  'Please deposit in the Recyclable bin.': 'deposit_recyclable',
  'Please deposit in the Non-Recyclable bin.': 'deposit_non_recyclable',
  'Warning! Hazardous waste detected. Do not deposit this item in any bin. Please remove it and follow the appropriate disposal procedure.': 'manual_hazardous',
  'Warning! Electronic waste detected. Manual review required. Please remove the item and sort it manually.': 'manual_electronic',
  'Warning! This item requires manual review. Please remove the item and sort it manually.': 'manual_general',
  'Thank you for helping us keep the planet clean!': 'completion_0',
  'Small actions make a big impact. Thank you for sorting responsibly!': 'completion_1',
  'Great job! Every correctly sorted item makes a difference.': 'completion_2',
  'Thank you for giving this material a better future!': 'completion_3',
  'One less item in the wrong bin. One more step towards a greener planet!': 'completion_4',
};

/** Minimum duration (ms) the Thank You completion overlay remains visible when voice fails or is disabled. */
export const MIN_COMPLETION_DISPLAY_MS = 2500;

/** Timeout (ms) waiting for HTMLAudioElement to start playing before host fallback kicks in. */
export const AUDIO_START_TIMEOUT_MS = 3000;

/** Maximum completion safety timeout (ms) preventing overlay hang if all audio backends stall. */
export const COMPLETION_SAFETY_TIMEOUT_MS = 12000;

/** Priority levels enforced by the centralized audio manager. */
export type AudioPriority = 'instruction' | 'completion' | 'manual_review' | 'emergency';

const PRIORITY_WEIGHT: Record<AudioPriority, number> = {
  instruction: 1,
  completion: 2,
  manual_review: 3,
  emergency: 4,
};

export interface AudioDiagnosticEvent {
  timestamp: string;
  clip: string | null;
  priority: AudioPriority;
  transport: 'browser_audio' | 'host_audio' | 'speech_synthesis' | 'manager';
  status: 'requested' | 'started' | 'completed' | 'fallback' | 'ignored_priority' | 'canceled' | 'error';
  detail?: string;
}

const MAX_DIAGNOSTICS = 30;
const _diagnostics: AudioDiagnosticEvent[] = [];

function recordDiagnostic(event: Omit<AudioDiagnosticEvent, 'timestamp'>): void {
  _diagnostics.push({
    timestamp: new Date().toISOString(),
    ...event,
  });
  if (_diagnostics.length > MAX_DIAGNOSTICS) {
    _diagnostics.shift();
  }
}

export function getAudioDiagnostics(): AudioDiagnosticEvent[] {
  return _diagnostics.slice();
}

export function getAudioManagerState(): {
  enabled: boolean;
  unlocked: boolean;
  activePriority: AudioPriority | null;
  speechSeq: number;
} {
  return {
    enabled: _enabled,
    unlocked: _unlocked,
    activePriority: _activePriority,
    speechSeq: _speechSeq,
  };
}

let _messageIndex = 0;

/** Sequential rotation through completion messages, preventing consecutive repeats. */
export function getNextCompletionMessage(): CompletionMessage {
  const msg = COMPLETION_MESSAGES[_messageIndex % COMPLETION_MESSAGES.length];
  _messageIndex = (_messageIndex + 1) % COMPLETION_MESSAGES.length;
  return msg;
}

function hasBrowserAudio(): boolean {
  return typeof window !== 'undefined' && typeof Audio === 'function';
}

function hasSpeechSynthesis(): boolean {
  return (
    typeof window !== 'undefined' &&
    'speechSynthesis' in window &&
    typeof SpeechSynthesisUtterance === 'function'
  );
}

/** Check whether browser MP3 playback or Web Speech API is supported.
 * Evaluated dynamically to support runtime mocking and late initialization. */
export function isVoiceSupported(): boolean {
  return hasBrowserAudio() || hasSpeechSynthesis();
}

/** Module-level state. */
let _enabled = true;
let _lastAnnouncedTxKey = '';
let _unlocked = false;
let _speechSeq = 0;
let _activePriority: AudioPriority | null = null;

/** Persistent single browser audio element reused across announcements. */
let _sharedAudio: HTMLAudioElement | null = null;
let _sharedAudioCtor: unknown = null;

/** Active timers, transport handles, and completion settlement handlers. */
let _activeCompletionSettle: (() => void) | null = null;
let _activeSafetyTimeout: ReturnType<typeof setTimeout> | null = null;
let _activeMinDisplayTimeout: ReturnType<typeof setTimeout> | null = null;
let _activeDeferTimer: ReturnType<typeof setTimeout> | null = null;
let _activeAudioStartTimer: ReturnType<typeof setTimeout> | null = null;
let _activeSpeechWatchdog: ReturnType<typeof setTimeout> | null = null;
let _activeUtterance: SpeechSynthesisUtterance | null = null;
let _activeAudio: HTMLAudioElement | null = null;
let _backendPlaybackActive = false;
let _backendAbortController: AbortController | null = null;
let _stopPromise: Promise<void> | null = null;
let _instructionFinishedListeners: Array<() => void> = [];

const CALM_AUDIO_PLAYBACK_RATE = 0.92;
const CALM_SPEECH_RATE = 0.88;
const INSTRUCTION_WAIT_CAP_MS = 3500;
const INTER_VOICE_GAP_MS = 220;

function notifyInstructionFinished(): void {
  if (_instructionFinishedListeners.length === 0) return;
  const listeners = _instructionFinishedListeners.splice(0, _instructionFinishedListeners.length);
  listeners.forEach((fn) => {
    try {
      fn();
    } catch {
      // ignore
    }
  });
}

const SILENT_WAV_DATA_URI =
  'data:audio/wav;base64,UklGRigAAABXQVZFZm10IBIAAAABAAEARKwAAIhYAQACABAAAABkYXRhAgAAAAEA';

function getSharedAudio(): HTMLAudioElement {
  const CurrentAudio = Audio;
  if (!_sharedAudio || _sharedAudioCtor !== CurrentAudio) {
    _sharedAudio = new CurrentAudio('');
    _sharedAudioCtor = CurrentAudio;
  }
  return _sharedAudio;
}

function getApiBaseUrl(): string {
  const configured = (import.meta as { env?: Record<string, string> })?.env?.VITE_API_URL;
  if (configured) return configured.replace(/\/$/, '');
  if (typeof window !== 'undefined' && window.location) {
    const proto = window.location.protocol === 'https:' ? 'https:' : 'http:';
    const host = window.location.hostname || 'localhost';
    return window.location.port === '8000' ? '' : `${proto}//${host}:8000`;
  }
  return 'http://localhost:8000';
}

function clearBrowserAudioWatchdog(): void {
  if (_activeAudioStartTimer) {
    clearTimeout(_activeAudioStartTimer);
    _activeAudioStartTimer = null;
  }
}

function clearSpeechWatchdog(): void {
  if (_activeSpeechWatchdog) {
    clearTimeout(_activeSpeechWatchdog);
    _activeSpeechWatchdog = null;
  }
}

function stopActiveBrowserAudio(): void {
  clearBrowserAudioWatchdog();
  if (_activeAudio) {
    const audio = _activeAudio;
    _activeAudio = null;
    try {
      audio.onended = null;
      audio.onerror = null;
      (audio as { onplaying?: (() => void) | null }).onplaying = null;
      (audio as { onstalled?: (() => void) | null }).onstalled = null;
      audio.pause();
      audio.currentTime = 0;
    } catch {
      // ignore cleanup failures on detached elements
    }
  }
}

function stopActiveTransports(): void {
  _speechSeq += 1;
  _activePriority = null;
  clearSpeechWatchdog();
  _activeUtterance = null;

  stopActiveBrowserAudio();

  if (_backendAbortController) {
    try {
      _backendAbortController.abort();
    } catch {
      // ignore
    }
    _backendAbortController = null;
  }

  if (_backendPlaybackActive) {
    _backendPlaybackActive = false;
    if (typeof fetch === 'function') {
      _stopPromise = fetch(`${getApiBaseUrl()}/api/audio/stop`, { method: 'POST' })
        .then(() => undefined)
        .catch(() => undefined)
        .finally(() => {
          _stopPromise = null;
        });
    }
  }

  if (hasSpeechSynthesis()) {
    try {
      window.speechSynthesis.cancel();
    } catch {
      // ignore
    }
  }
}

/** Check whether a new request can preempt any active playback under priority rules. */
function canPreempt(nextPriority: AudioPriority, text: string): boolean {
  if (_activePriority === null) return true;
  if (PRIORITY_WEIGHT[nextPriority] >= PRIORITY_WEIGHT[_activePriority]) {
    return true;
  }
  const clip = VOICE_CLIP_BY_TEXT[text] ?? null;
  recordDiagnostic({
    clip,
    priority: nextPriority,
    transport: 'manager',
    status: 'ignored_priority',
    detail: `Active priority ${_activePriority} > incoming ${nextPriority}`,
  });
  console.info(
    `[Voice] Ignored lower-priority '${nextPriority}' while '${_activePriority}' is active.`,
  );
  return false;
}

/* ── Public API ───────────────────────────────────────────────────── */

export function isVoiceEnabled(): boolean {
  return _enabled && isVoiceSupported();
}

export function setVoiceEnabled(enabled: boolean): void {
  _enabled = enabled;
  if (!enabled) {
    const settleCompletion = _activeCompletionSettle;
    cancelSpeech();
    if (settleCompletion) {
      settleCompletion();
    }
  }
}

/** Call once on first user interaction (click / touch) to prime persistent HTMLAudioElement
 *  and resume SpeechSynthesis without dispatching an empty utterance. */
export function unlockAudio(): void {
  if (_unlocked || !isVoiceSupported()) return;
  _unlocked = true;

  if (hasBrowserAudio() && _activePriority === null && !_activeAudio) {
    try {
      const audio = getSharedAudio();
      audio.preload = 'auto';
      audio.muted = true;
      audio.src = SILENT_WAV_DATA_URI;
      const p = audio.play();
      if (p && typeof p.then === 'function') {
        p.then(() => {
          if (_activePriority === null && !_activeAudio) {
            try {
              audio.pause();
              audio.currentTime = 0;
            } catch {
              // ignore
            }
          }
          audio.muted = false;
        }).catch(() => {
          audio.muted = false;
        });
      } else {
        audio.muted = false;
      }
    } catch {
      // best-effort unlock
    }
  }

  if (hasSpeechSynthesis()) {
    try {
      window.speechSynthesis.getVoices();
      if (window.speechSynthesis.paused) {
        window.speechSynthesis.resume();
      }
    } catch {
      // best-effort
    }
  }
}

/** Determine the appropriate manual-review speech text based on classification fields. */
export function getManualReviewVoiceText(cr?: ClassificationResult | null): string {
  if (cr?.isHazardous) {
    return 'Warning! Hazardous waste detected. Do not deposit this item in any bin. Please remove it and follow the appropriate disposal procedure.';
  }

  const reason = (cr?.reason || '').toLowerCase();
  const name = (cr?.wasteName || '').toLowerCase();
  const cat = (cr?.category || '').toLowerCase();

  const isElectronic =
    reason.includes('electronic') ||
    name.includes('electronic') ||
    cat.includes('electronic') ||
    reason.includes('e-waste') ||
    name.includes('e-waste') ||
    cat.includes('e-waste') ||
    reason.includes('battery') ||
    name.includes('battery') ||
    reason.includes('circuit') ||
    name.includes('circuit') ||
    reason.includes('device') ||
    name.includes('phone') ||
    name.includes('cable');

  if (isElectronic) {
    return 'Warning! Electronic waste detected. Manual review required. Please remove the item and sort it manually.';
  }

  return 'Warning! This item requires manual review. Please remove the item and sort it manually.';
}

/** Announce a high-priority manual-review or hazardous emergency warning once per transaction. */
export function announceManualReview(cr: ClassificationResult | null, transactionKey: string): void {
  if (!_enabled || !isVoiceSupported()) return;
  if (transactionKey === _lastAnnouncedTxKey) return;

  const text = getManualReviewVoiceText(cr);
  const priority: AudioPriority = cr?.isHazardous ? 'emergency' : 'manual_review';
  if (!canPreempt(priority, text)) return;

  _lastAnnouncedTxKey = transactionKey;
  cancelSpeech();
  speakInternal(text, priority);
}

/** Announce a critical emergency alert that preempts all other kiosk audio. */
export function announceEmergency(text: string, transactionKey?: string): void {
  if (!_enabled || !isVoiceSupported()) return;
  if (transactionKey && transactionKey === _lastAnnouncedTxKey) return;
  if (!canPreempt('emergency', text)) return;

  if (transactionKey) _lastAnnouncedTxKey = transactionKey;
  cancelSpeech();
  speakInternal(text, 'emergency');
}

/** Speak a bin-deposit instruction exactly once per transaction.
 *  Lower priority: never interrupts active manual review, emergency, or completion speech. */
export function announceDeposit(binDisplayName: string, transactionKey: string): void {
  if (!_enabled || !isVoiceSupported()) return;
  if (transactionKey === _lastAnnouncedTxKey) return;

  const text = `Please deposit in the ${binDisplayName} bin.`;
  if (!canPreempt('instruction', text)) return;

  _lastAnnouncedTxKey = transactionKey;
  cancelSpeech();
  speakInternal(text, 'instruction');
}

/** Speak the selected environmental message on confirmed deposit.
 *  Invokes onEnd ONLY when speech completes (or after MIN_COMPLETION_DISPLAY_MS
 *  on failure / mute) so the 5-second return-to-idle timer starts accurately afterward. */
export function announceCompletion(
  message: CompletionMessage,
  onEnd: () => void,
  transactionKey: string,
): void {
  const wasInstructionActive = _activePriority === 'instruction';
  if (!wasInstructionActive) {
    cancelSpeech();
  } else if (_activeDeferTimer) {
    clearTimeout(_activeDeferTimer);
    _activeDeferTimer = null;
  }
  _lastAnnouncedTxKey = transactionKey;

  const shownAt = Date.now();
  let finished = false;

  const clearTimers = () => {
    if (_activeDeferTimer) {
      clearTimeout(_activeDeferTimer);
      _activeDeferTimer = null;
    }
    if (_activeSafetyTimeout) {
      clearTimeout(_activeSafetyTimeout);
      _activeSafetyTimeout = null;
    }
    if (_activeMinDisplayTimeout) {
      clearTimeout(_activeMinDisplayTimeout);
      _activeMinDisplayTimeout = null;
    }
    _activeCompletionSettle = null;
  };

  const invokeAfterMinDuration = () => {
    if (finished) return;
    finished = true;
    clearTimers();
    _activePriority = null;
    const elapsed = Date.now() - shownAt;
    const remaining = Math.max(0, MIN_COMPLETION_DISPLAY_MS - elapsed);
    if (remaining === 0) {
      onEnd();
      return;
    }
    _activeMinDisplayTimeout = setTimeout(() => {
      _activeMinDisplayTimeout = null;
      onEnd();
    }, remaining);
  };

  const finishImmediately = () => {
    if (finished) return;
    finished = true;
    clearTimers();
    _activePriority = null;
    _activeUtterance = null;
    onEnd();
  };

  // Fallback if audio is disabled or unavailable: hold overlay for full visual duration
  if (!_enabled || !isVoiceSupported()) {
    _activeCompletionSettle = invokeAfterMinDuration;
    _activeSafetyTimeout = setTimeout(() => {
      invokeAfterMinDuration();
    }, MIN_COMPLETION_DISPLAY_MS);
    return;
  }

  _activeCompletionSettle = invokeAfterMinDuration;

  const startCompletionVoice = () => {
    if (finished || !_enabled || !isVoiceSupported()) return;
    if (_activeSafetyTimeout) {
      clearTimeout(_activeSafetyTimeout);
      _activeSafetyTimeout = null;
    }
    _activeSafetyTimeout = setTimeout(() => {
      recordDiagnostic({
        clip: VOICE_CLIP_BY_TEXT[message.voiceText] ?? null,
        priority: 'completion',
        transport: 'manager',
        status: 'error',
        detail: 'Completion safety timeout reached',
      });
      console.warn('[Voice] Completion safety timeout reached; stopping stalled audio cleanly.');
      stopActiveTransports();
      finishImmediately();
    }, COMPLETION_SAFETY_TIMEOUT_MS);

    speakInternal(message.voiceText, 'completion', {
      onEnd: finishImmediately,
      onError: invokeAfterMinDuration,
    });
  };

  // Hard safety guard while waiting for active instruction + completion speech
  _activeSafetyTimeout = setTimeout(() => {
    stopActiveTransports();
    finishImmediately();
  }, COMPLETION_SAFETY_TIMEOUT_MS + INSTRUCTION_WAIT_CAP_MS);

  if (wasInstructionActive) {
    // Wait cleanly for the deposit instruction to finish instead of cutting it off mid-sentence
    let launched = false;
    const triggerAfterGap = () => {
      if (launched || finished) return;
      launched = true;
      if (_activeDeferTimer) {
        clearTimeout(_activeDeferTimer);
      }
      _activeDeferTimer = setTimeout(() => {
        _activeDeferTimer = null;
        if (!finished) {
          if (_activePriority !== null || _activeAudio !== null || _backendPlaybackActive) {
            stopActiveTransports();
          }
          startCompletionVoice();
        }
      }, INTER_VOICE_GAP_MS);
    };
    _instructionFinishedListeners.push(triggerAfterGap);
    _activeDeferTimer = setTimeout(() => {
      _activeDeferTimer = null;
      triggerAfterGap();
    }, INSTRUCTION_WAIT_CAP_MS);
    return;
  }

  startCompletionVoice();
}

/** Cancel any queued or in-progress speech across the kiosk. */
export function cancelSpeech(): void {
  if (_activeDeferTimer) {
    clearTimeout(_activeDeferTimer);
    _activeDeferTimer = null;
  }
  _instructionFinishedListeners = [];
  if (_activeSafetyTimeout) {
    clearTimeout(_activeSafetyTimeout);
    _activeSafetyTimeout = null;
  }
  if (_activeMinDisplayTimeout) {
    clearTimeout(_activeMinDisplayTimeout);
    _activeMinDisplayTimeout = null;
  }
  _activeCompletionSettle = null;
  stopActiveTransports();
}

/** Reset the duplicate-guard so a fresh transaction can be announced. */
export function resetAnnouncementGuard(): void {
  _lastAnnouncedTxKey = '';
}

/* ── Internal Audio & Speech Dispatchers ────────────────────────────── */

interface SpeakCallbacks {
  onStart?: () => void;
  onEnd?: () => void;
  onError?: (err: unknown) => void;
}

function speakInternal(
  text: string,
  priority: AudioPriority,
  callbacks?: SpeakCallbacks,
): void {
  const mySeq = _speechSeq;
  _activePriority = priority;
  const clipKey = VOICE_CLIP_BY_TEXT[text] ?? null;

  recordDiagnostic({
    clip: clipKey,
    priority,
    transport: hasBrowserAudio() ? 'browser_audio' : 'speech_synthesis',
    status: 'requested',
  });

  const wrappedCallbacks: SpeakCallbacks = {
    onStart: () => {
      if (mySeq !== _speechSeq) return;
      callbacks?.onStart?.();
    },
    onEnd: () => {
      if (mySeq !== _speechSeq) return;
      const endedPriority = _activePriority;
      _activePriority = null;
      if (endedPriority === 'instruction') {
        notifyInstructionFinished();
      }
      callbacks?.onEnd?.();
    },
    onError: (err) => {
      if (mySeq !== _speechSeq) return;
      const endedPriority = _activePriority;
      _activePriority = null;
      if (endedPriority === 'instruction') {
        notifyInstructionFinished();
      }
      callbacks?.onError?.(err);
    },
  };

  if (hasBrowserAudio()) {
    playBrowserAudioClip(text, priority, mySeq, wrappedCallbacks);
    return;
  }
  if (hasSpeechSynthesis()) {
    speakViaSpeechSynthesis(text, priority, mySeq, wrappedCallbacks);
    return;
  }
  wrappedCallbacks.onError?.(new Error('no-voice-backend'));
}

function playBrowserAudioClip(
  text: string,
  priority: AudioPriority,
  mySeq: number,
  callbacks?: SpeakCallbacks,
): void {
  const clipKey = VOICE_CLIP_BY_TEXT[text];
  if (!clipKey) {
    void playViaBackendThenSpeechFallback(undefined, text, priority, mySeq, callbacks);
    return;
  }

  try {
    const audio = getSharedAudio();
    // Reset before attaching handlers for this sequence
    stopActiveBrowserAudio();
    audio.muted = false;
    audio.volume = 1.0;
    audio.playbackRate = CALM_AUDIO_PLAYBACK_RATE;
    audio.preload = 'auto';
    audio.src = `/audio/${clipKey}.mp3`;
    if (typeof audio.load === 'function') {
      audio.load();
    }
    _activeAudio = audio;

    let settled = false;
    let playbackConfirmed = false;

    const finishBrowserError = (reason: string) => {
      if (settled || mySeq !== _speechSeq) return;
      settled = true;
      stopActiveBrowserAudio();
      recordDiagnostic({
        clip: clipKey,
        priority,
        transport: 'browser_audio',
        status: 'fallback',
        detail: reason,
      });
      console.warn(`[Voice] Browser audio failed (${reason}); falling back to host sink.`);
      void playViaBackendThenSpeechFallback(clipKey, text, priority, mySeq, callbacks);
    };

    const isDomMediaElement =
      typeof audio.readyState === 'number' && typeof audio.paused === 'boolean';

    audio.onended = () => {
      if (settled || mySeq !== _speechSeq) return;
      settled = true;
      stopActiveBrowserAudio();
      recordDiagnostic({
        clip: clipKey,
        priority,
        transport: 'browser_audio',
        status: 'completed',
      });
      callbacks?.onEnd?.();
    };

    audio.onerror = () => {
      finishBrowserError('media-error');
    };

    (audio as { onplaying?: (() => void) | null }).onplaying = () => {
      if (settled || mySeq !== _speechSeq) return;
      playbackConfirmed = true;
      clearBrowserAudioWatchdog();
      recordDiagnostic({
        clip: clipKey,
        priority,
        transport: 'browser_audio',
        status: 'started',
      });
    };

    // Detect stalled decoder/sink if Chromium fails to progress after play() starts
    _activeAudioStartTimer = setTimeout(() => {
      if (settled || mySeq !== _speechSeq) return;
      if (!isDomMediaElement) return;
      const progressed = playbackConfirmed || audio.currentTime > 0;
      if (!progressed || audio.paused) {
        finishBrowserError('start-timeout');
      }
    }, AUDIO_START_TIMEOUT_MS);

    const playPromise = audio.play();
    if (playPromise && typeof playPromise.then === 'function') {
      playPromise
        .then(() => {
          if (settled || mySeq !== _speechSeq) {
            if (_activeAudio === audio) {
              stopActiveBrowserAudio();
            }
            return;
          }
          if (!isDomMediaElement) {
            playbackConfirmed = true;
            clearBrowserAudioWatchdog();
          }
          callbacks?.onStart?.();
        })
        .catch((err) => {
          finishBrowserError(err?.name || String(err));
        });
    } else {
      if (!isDomMediaElement) {
        playbackConfirmed = true;
        clearBrowserAudioWatchdog();
      }
      callbacks?.onStart?.();
    }
  } catch (err: any) {
    finishInitFailure(clipKey, text, priority, mySeq, err, callbacks);
  }
}

function finishInitFailure(
  clipKey: string,
  text: string,
  priority: AudioPriority,
  mySeq: number,
  err: any,
  callbacks?: SpeakCallbacks,
): void {
  recordDiagnostic({
    clip: clipKey,
    priority,
    transport: 'browser_audio',
    status: 'fallback',
    detail: err?.message || 'init-failed',
  });
  console.warn('[Voice] Failed initializing Audio element, using host audio fallback:', err);
  void playViaBackendThenSpeechFallback(clipKey, text, priority, mySeq, callbacks);
}

async function playViaBackendThenSpeechFallback(
  clipKey: string | undefined,
  text: string,
  priority: AudioPriority,
  mySeq: number,
  callbacks?: SpeakCallbacks,
): Promise<void> {
  if (_stopPromise) {
    try {
      await _stopPromise;
    } catch {
      // ignore stop promise rejection
    }
  }
  if (mySeq !== _speechSeq || !_enabled) {
    return;
  }

  if (typeof fetch !== 'function') {
    if (hasSpeechSynthesis()) {
      speakViaSpeechSynthesis(text, priority, mySeq, callbacks);
      return;
    }
    callbacks?.onError?.(new Error('host-audio-unavailable'));
    return;
  }

  _backendPlaybackActive = true;
  const controller = typeof AbortController === 'function' ? new AbortController() : null;
  _backendAbortController = controller;

  try {
    recordDiagnostic({
      clip: clipKey ?? null,
      priority,
      transport: 'host_audio',
      status: 'started',
    });
    callbacks?.onStart?.();

    const resp = await fetch(`${getApiBaseUrl()}/api/audio/play`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ clip: clipKey ?? null, text }),
      signal: controller?.signal,
    });
    if (_backendAbortController === controller) {
      _backendAbortController = null;
    }
    _backendPlaybackActive = false;

    if (mySeq !== _speechSeq) return;
    if (!resp.ok) {
      throw new Error(`host-audio-http-${resp.status}`);
    }

    const data = await resp.json().catch(() => null);
    if (mySeq !== _speechSeq) return;
    if (data?.status === 'canceled') {
      recordDiagnostic({
        clip: clipKey ?? null,
        priority,
        transport: 'host_audio',
        status: 'canceled',
      });
      return;
    }

    if (data?.completed) {
      recordDiagnostic({
        clip: clipKey ?? null,
        priority,
        transport: 'host_audio',
        status: 'completed',
      });
      callbacks?.onEnd?.();
      return;
    }

    throw new Error(`host-audio-${data?.status || 'failed'}`);
  } catch (err: any) {
    if (_backendAbortController === controller) {
      _backendAbortController = null;
    }
    _backendPlaybackActive = false;
    if (mySeq !== _speechSeq || err?.name === 'AbortError') return;

    recordDiagnostic({
      clip: clipKey ?? null,
      priority,
      transport: 'host_audio',
      status: 'error',
      detail: err?.message || String(err),
    });
    console.warn('[Voice] Host audio fallback failed:', err);

    if (hasSpeechSynthesis()) {
      recordDiagnostic({
        clip: clipKey ?? null,
        priority,
        transport: 'speech_synthesis',
        status: 'fallback',
        detail: 'host-audio-failed',
      });
      speakViaSpeechSynthesis(text, priority, mySeq, callbacks);
      return;
    }

    callbacks?.onError?.(err);
  }
}

function speakViaSpeechSynthesis(
  text: string,
  priority: AudioPriority,
  mySeq: number,
  callbacks?: SpeakCallbacks,
): void {
  const clipKey = VOICE_CLIP_BY_TEXT[text] ?? null;
  try {
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = 'en-US';
    utterance.rate = CALM_SPEECH_RATE;
    utterance.pitch = 1.0;
    utterance.volume = 1.0;

    const voices = window.speechSynthesis.getVoices();
    const english = voices.filter((v) => v.lang.startsWith('en'));
    const preferred =
      english.find((v) => /google|natural|female/i.test(v.name)) || english[0];
    if (preferred) utterance.voice = preferred;

    let started = false;
    let settled = false;

    utterance.onstart = () => {
      if (settled || mySeq !== _speechSeq) return;
      started = true;
      clearSpeechWatchdog();
      recordDiagnostic({
        clip: clipKey,
        priority,
        transport: 'speech_synthesis',
        status: 'started',
      });
      callbacks?.onStart?.();
    };

    utterance.onend = () => {
      if (settled || mySeq !== _speechSeq) return;
      settled = true;
      clearSpeechWatchdog();
      _activeUtterance = null;
      recordDiagnostic({
        clip: clipKey,
        priority,
        transport: 'speech_synthesis',
        status: 'completed',
      });
      callbacks?.onEnd?.();
    };

    utterance.onerror = (e) => {
      if (settled || mySeq !== _speechSeq) return;
      if (e.error !== 'canceled') {
        settled = true;
        clearSpeechWatchdog();
        _activeUtterance = null;
        recordDiagnostic({
          clip: clipKey,
          priority,
          transport: 'speech_synthesis',
          status: 'error',
          detail: String(e.error || 'unknown'),
        });
        console.warn('[Voice] SpeechSynthesis error:', e.error);
        callbacks?.onError?.(e);
      }
    };

    _activeUtterance = utterance;
    clearSpeechWatchdog();
    _activeSpeechWatchdog = setTimeout(() => {
      _activeSpeechWatchdog = null;
      if (settled || started || mySeq !== _speechSeq) return;
      if (!window.speechSynthesis.pending) {
        settled = true;
        _activeUtterance = null;
        console.warn('[Voice] Speech never started (no TTS backend?) — invoking error handler.');
        try {
          window.speechSynthesis.cancel();
        } catch {
          // ignore
        }
        callbacks?.onError?.(new Error('speech-not-started'));
      }
    }, 1500);

    window.speechSynthesis.speak(utterance);
  } catch (err) {
    clearSpeechWatchdog();
    _activeUtterance = null;
    console.warn('[Voice] Failed to speak utterance:', err);
    callbacks?.onError?.(err);
  }
}
