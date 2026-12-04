/**
 * Sortyx Smart Bin Frontend Test Suite
 * Tests:
 * 1-6. Voice guidance, completion messages, MP3 fallback, and bin colours
 * 7. Independent WebSocket bin-data merge (fill vs weight isolation & staleness)
 * 8. Deposit confirmation integrity (confirmed vs unconfirmed vs unavailable)
 * 9. Centralized state machine, 5-stage process progression, completion voiceover lock & 5s idle countdown
 * 10. Repeated approach cancellation, manual review, system health levels & IST date formatting
 */

import {
  getManualReviewVoiceText,
  announceManualReview,
  announceDeposit,
  announceCompletion,
  announceEmergency,
  cancelSpeech,
  resetAnnouncementGuard,
  setVoiceEnabled,
  unlockAudio,
  getAudioDiagnostics,
  getAudioManagerState,
  COMPLETION_MESSAGES,
  getNextCompletionMessage,
} from './services/voice.ts';
import { getBinConfig } from './components/BinStatusCard.ts';
import {
  appReducer,
  createInitialState,
  dispatch,
  getState,
  getSystemHealthLevel,
  isFillReadingFresh,
  isWeightReadingFresh,
  mergeBinData,
  resetStoreForTests,
  RETURN_TO_IDLE_DELAY_MS,
  SENSOR_STALE_MS,
} from './store.ts';
import { handleWSMessage } from './websocket.ts';
import { getActiveStageIndex, PROCESS_STAGES } from './components/SortingProgress.ts';
import { getIstDateKey } from './time.ts';
import { SystemState, type BinStatus, type ClassificationResult } from './types/index.ts';

declare const process: any;

let passCount = 0;
let failCount = 0;

function assert(condition: boolean, testName: string, detail?: string) {
  if (condition) {
    console.log(`  [PASS] ${testName}`);
    passCount++;
  } else {
    console.error(`  [FAIL] ${testName}${detail ? ': ' + detail : ''}`);
    failCount++;
  }
}

// ── Mock Web Speech API for Node environment ────────────────────────
let spokenUtterances: any[] = [];
let lastSpokenUtterance: any = null;

class MockSpeechSynthesisUtterance {
  text: string;
  lang = 'en-US';
  rate = 1.0;
  pitch = 1.0;
  volume = 1.0;
  voice: any = null;
  onstart: (() => void) | null = null;
  onend: (() => void) | null = null;
  onerror: ((err: any) => void) | null = null;

  constructor(text: string) {
    this.text = text;
  }
}

const mockSpeechSynthesis = {
  speaking: false,
  pending: false,
  paused: false,
  speak(u: any) {
    spokenUtterances.push(u);
    lastSpokenUtterance = u;
    if (u.onstart) u.onstart();
  },
  cancel() {
    spokenUtterances = [];
    lastSpokenUtterance = null;
  },
  resume() {},
  getVoices() {
    return [{ name: 'Google US English', lang: 'en-US' }];
  },
};

(globalThis as any).window = {
  speechSynthesis: mockSpeechSynthesis,
};
(globalThis as any).SpeechSynthesisUtterance = MockSpeechSynthesisUtterance;

function msg1Ref() {
  return COMPLETION_MESSAGES[0];
}

async function runTests() {
  console.log('\n=== SORTYX SMART BIN FRONTEND TEST SUITE ===\n');

  // ── TEST GROUP 1: Manual-Review Voice Announcements ─────────────────
  console.log('1. Manual-Review Voice Announcements:');

  const electronicItem: ClassificationResult = {
    wasteName: 'Old Smartphone Circuit',
    reason: 'Electronic e-waste component detected',
    category: null,
    confidence: 0.95,
    isHazardous: false,
    requiresManualReview: true,
  };
  const electronicVoice = getManualReviewVoiceText(electronicItem);
  assert(
    electronicVoice.includes('Electronic waste detected') && electronicVoice.includes('sort it manually'),
    'Electronic waste produces specific electronic warning speech',
    electronicVoice,
  );

  const hazardousItem: ClassificationResult = {
    wasteName: 'Chemical Solvent',
    reason: 'Corrosive chemical container',
    category: null,
    confidence: 0.98,
    isHazardous: true,
    requiresManualReview: true,
  };
  const hazardousVoice = getManualReviewVoiceText(hazardousItem);
  assert(
    hazardousVoice.includes('Hazardous waste detected') && hazardousVoice.includes('Do not deposit this item in any bin'),
    'Hazardous waste produces specific hazardous warning speech',
    hazardousVoice,
  );

  const generalManualItem: ClassificationResult = {
    wasteName: 'Unidentified composite object',
    reason: 'Cannot determine recyclable composition',
    category: null,
    confidence: 0.42,
    isHazardous: false,
    requiresManualReview: true,
  };
  const generalVoice = getManualReviewVoiceText(generalManualItem);
  assert(
    generalVoice.includes('Warning! This item requires manual review') && generalVoice.includes('sort it manually'),
    'Other manual review items produce standard manual review warning speech',
    generalVoice,
  );

  resetAnnouncementGuard();
  spokenUtterances = [];
  announceManualReview(electronicItem, 'tx-1-electronic');
  const countAfterFirst = spokenUtterances.length;
  announceManualReview(electronicItem, 'tx-1-electronic');
  assert(
    countAfterFirst === 1 && spokenUtterances.length === 1,
    'Duplicate WebSocket message does not repeat manual review announcement',
  );

  // ── TEST GROUP 2: Environmental Completion Messages & Voice Matching ──
  console.log('\n2. Environmental Completion Messages & Voice Matching:');

  assert(COMPLETION_MESSAGES.length === 5, 'Exactly 5 environmental completion messages are maintained');

  const msg2 = COMPLETION_MESSAGES[1];
  assert(
    msg2.displayText === 'Small actions. Big impact. Thank you for sorting responsibly!' &&
      msg2.voiceText === 'Small actions make a big impact. Thank you for sorting responsibly!',
    'Message 2 has correctly matched display text and spoken voice text',
  );

  const msg5 = COMPLETION_MESSAGES[4];
  assert(
    msg5.displayText === 'One less item in the wrong bin. One step towards a greener planet!' &&
      msg5.voiceText === 'One less item in the wrong bin. One more step towards a greener planet!',
    'Message 5 has correctly matched display text and spoken voice text',
  );

  const seen: string[] = [];
  for (let i = 0; i < 10; i++) {
    seen.push(getNextCompletionMessage().displayText);
  }
  let hasConsecutiveRepeat = false;
  for (let i = 1; i < seen.length; i++) {
    if (seen[i] === seen[i - 1]) hasConsecutiveRepeat = true;
  }
  assert(!hasConsecutiveRepeat, 'Message rotation prevents consecutive identical messages');

  // ── TEST GROUP 3: Speech Lifecycle & Completion Screen Waiting ──────
  console.log('\n3. Speech Lifecycle & Completion Screen Waiting:');

  resetAnnouncementGuard();
  spokenUtterances = [];
  let onEndCalled = false;

  announceCompletion(
    msg2,
    () => {
      onEndCalled = true;
    },
    'tx-completion-1',
  );

  assert(spokenUtterances.length === 1, 'Completion speech is enqueued');
  assert(spokenUtterances[0].text === msg2.voiceText, 'Spoken voice matches current selected completion message');
  assert(!onEndCalled, 'Completion screen callback has NOT fired while speech is playing');

  if (lastSpokenUtterance && lastSpokenUtterance.onend) {
    lastSpokenUtterance.onend();
  }
  assert(onEndCalled, 'Completion screen callback fires when speech onend completes');

  setVoiceEnabled(false);
  let disabledCallbackFired = false;
  announceCompletion(
    msg1Ref(),
    () => {
      disabledCallbackFired = true;
    },
    'tx-completion-disabled',
  );

  await new Promise((r) => setTimeout(r, 2600));
  assert(disabledCallbackFired, 'When voice is disabled, fallback timer triggers completion callback safely');
  setVoiceEnabled(true);

  // ── TEST GROUP 4: Bin Indicator Colours (Dark Vibrant Tokens) ────────
  console.log('\n4. Bin Indicator Colours:');

  const baseBin1 = createInitialState().binStatuses[0];
  const cfg1 = getBinConfig({ ...baseBin1, id: 'bin_1', binNumber: 1, category: 'glass_metal' });
  assert(
    cfg1.cssVarPrefix === '--bin-glass' &&
      cfg1.color === '#2563eb' &&
      cfg1.cardBg === '#08142b' &&
      cfg1.borderColor === '#3b82f6',
    'Bin 1 (Glass/Metal) resolves to dark navy #08142b with vibrant blue border #3b82f6',
  );

  const cfg2 = getBinConfig({ ...baseBin1, id: 'bin_2', binNumber: 2, category: 'recyclable' });
  assert(
    cfg2.cssVarPrefix === '--bin-recyclable' &&
      cfg2.color === '#16a34a' &&
      cfg2.cardBg === '#071f14' &&
      cfg2.borderColor === '#22c55e',
    'Bin 2 (Recyclable) resolves to dark forest #071f14 with vibrant green border #22c55e',
  );

  const cfg3 = getBinConfig({ ...baseBin1, id: 'bin_3', binNumber: 3, category: 'non_recyclable' });
  assert(
    cfg3.cssVarPrefix === '--bin-non-recyclable' &&
      cfg3.color === '#64748b' &&
      cfg3.cardBg === '#141821' &&
      cfg3.borderColor === '#94a3b8',
    'Bin 3 (Non-Recyclable) resolves to deep charcoal #141821 with neutral grey border #94a3b8',
  );

  // ── TEST GROUP 5: Coordinated Queue - No Overlapping Announcements ───
  console.log('\n5. Coordinated Queue & Speech Cancellation:');

  resetAnnouncementGuard();
  spokenUtterances = [];
  announceDeposit('Recyclable', 'tx-open-1');
  assert(spokenUtterances.length === 1, 'Bin-opening deposit instruction announced');

  announceManualReview(hazardousItem, 'tx-manual-1');
  assert(
    lastSpokenUtterance.text.includes('Hazardous waste detected'),
    'Manual review immediately overrides any existing announcement in coordinated queue',
  );

  spokenUtterances = [];
  unlockAudio();
  assert(
    spokenUtterances.length === 0,
    'unlockAudio does not enqueue an empty utterance that could wedge speech-dispatcher',
  );

  // ── TEST GROUP 6: MP3 Voice Clips, Autoplay Fallback & Completion Hold ──
  console.log('\n6. MP3 Voice Clips, Host Autoplay Fallback & Completion Hold:');
  const voiceMod = await import('./services/voice');
  assert(
    Object.keys(voiceMod.VOICE_CLIP_BY_TEXT).length === 11,
    'All 11 kiosk phrases map to static soothing female MP3 clips',
  );

  const origAudio = (globalThis as any).Audio;
  const origFetch = (globalThis as any).fetch;
  try {
    const backendRequests: Array<{ url: string; body: any }> = [];
    (globalThis as any).Audio = class BlockedAudio {
      volume = 1;
      onended: (() => void) | null = null;
      onerror: ((e: unknown) => void) | null = null;
      src: string;
      constructor(src: string) {
        this.src = src;
      }
      play() {
        const err = new Error('play() failed because user did not interact');
        err.name = 'NotAllowedError';
        return Promise.reject(err);
      }
      pause() {}
      currentTime = 0;
    };
    (globalThis as any).fetch = async (url: string, init?: { body?: string }) => {
      backendRequests.push({ url, body: init?.body ? JSON.parse(init.body) : null });
      return {
        ok: true,
        json: async () => ({ status: 'completed', completed: true }),
      };
    };

    resetAnnouncementGuard();
    let fallbackCompletionDone = false;
    announceCompletion(
      msg1Ref(),
      () => {
        fallbackCompletionDone = true;
      },
      'tx-audio-fallback-1',
    );
    await new Promise((r) => setTimeout(r, 40));
    assert(
      backendRequests.length === 1 &&
        backendRequests[0].url.endsWith('/api/audio/play') &&
        backendRequests[0].body?.clip === 'completion_0',
      'Browser NotAllowedError automatically falls back to POST /api/audio/play with completion_0',
    );
    assert(
      fallbackCompletionDone,
      'Host audio completion cleanly resolves the Thank You completion callback',
    );
  } finally {
    if (origAudio === undefined) delete (globalThis as any).Audio;
    else (globalThis as any).Audio = origAudio;
    if (origFetch === undefined) delete (globalThis as any).fetch;
    else (globalThis as any).fetch = origFetch;
  }

  // ── TEST GROUP 7: Independent WS Bin-Data Merge & Staleness ──────────
  console.log('\n7. Independent Bin-Data Merge & Sensor Integrity:');

  let bin: BinStatus = createInitialState().binStatuses[0];
  const t0 = 1_000_000;

  // 1) Weight update arrives first (calibrated, capacity configured)
  bin = mergeBinData(
    bin,
    {
      _source: 'weight',
      bin_id: 'glass_metal',
      is_calibrated: true,
      load_cell_connected: true,
      weight_capacity_configured: true,
      max_weight_g: 5000,
      weight_g: 2100,
      weight_kg: 2.1,
      weight_percentage: 42.0,
      weight_updated_at: '2026-11-26T10:00:00Z',
    },
    t0,
  );
  assert(
    bin.weightPercentage === 42.0 && isWeightReadingFresh(bin, t0 + 1000),
    'Weight update populates weightPercentage and marks weight reading fresh',
  );
  assert(
    bin.fillPercentage === null && !isFillReadingFresh(bin, t0 + 1000),
    'Weight update leaves ultrasonic fillPercentage unavailable (never defaults to 0%)',
  );

  // 2) Ultrasonic bin_status_update arrives with null weight defaults — must NOT clobber weight!
  const t1 = t0 + 5000;
  bin = mergeBinData(
    bin,
    {
      _source: 'fill',
      bin_id: 'glass_metal',
      fill_percentage: 65.0,
      fill_available: true,
      distance_cm: 12.5,
      sensor_status: 'online',
      fill_updated_at: '2026-11-26T10:00:05Z',
      weight_kg: null,
      is_calibrated: null,
      load_cell_connected: null,
    },
    t1,
  );
  assert(
    bin.fillPercentage === 65.0 && isFillReadingFresh(bin, t1 + 1000),
    'Ultrasonic update populates fillPercentage and fillReceivedAtMs',
  );
  assert(
    bin.weightPercentage === 42.0 && bin.isCalibrated === true && bin.loadCellConnected === true && bin.weightReceivedAtMs === t0,
    'Ultrasonic update NEVER overwrites existing valid load-cell weight data or timestamp',
  );

  // 3) Subsequent weight_update must NOT clobber ultrasonic fill!
  const t2 = t1 + 3000;
  bin = mergeBinData(
    bin,
    {
      _source: 'weight',
      bin_id: 'glass_metal',
      is_calibrated: true,
      load_cell_connected: true,
      weight_capacity_configured: true,
      max_weight_g: 5000,
      weight_g: 2400,
      weight_kg: 2.4,
      weight_percentage: 48.0,
    },
    t2,
  );
  assert(
    bin.weightPercentage === 48.0 && bin.fillPercentage === 65.0 && bin.fillReceivedAtMs === t1,
    'Weight update NEVER overwrites existing ultrasonic fillPercentage or fill timestamp',
  );

  // 4) Unconfigured capacity keeps weightPercentage null even if calibrated
  const unconfiguredCapBin = mergeBinData(
    createInitialState().binStatuses[1],
    {
      _source: 'weight',
      is_calibrated: true,
      load_cell_connected: true,
      weight_capacity_configured: false,
      max_weight_g: null,
      weight_kg: 1.2,
      weight_percentage: null,
    },
    t2,
  );
  assert(
    unconfiguredCapBin.weightPercentage === null && !isWeightReadingFresh(unconfiguredCapBin, t2),
    'Unknown max weight capacity keeps weightPercentage strictly null/unavailable',
  );

  // 5) Stale reading detection
  assert(
    !isFillReadingFresh(bin, t1 + SENSOR_STALE_MS + 1000) &&
      !isWeightReadingFresh(bin, t2 + SENSOR_STALE_MS + 1000),
    'Sensor readings past SENSOR_STALE_MS are flagged stale/unavailable',
  );

  // ── TEST GROUP 8: Deposit Integrity & 5-Stage Process Progression ────
  console.log('\n8. Deposit Confirmation Integrity & 5-Stage Process:');

  assert(PROCESS_STAGES.length === 5, 'Exactly 5 sorting process stages are defined');

  resetStoreForTests();
  handleWSMessage({ type: 'state_update', payload: { state: 'person_detected' } });
  assert(getState().uiPhase === 'APPROACH_DETECTED', 'person_detected transitions IDLE -> APPROACH_DETECTED');

  handleWSMessage({ type: 'state_update', payload: { state: 'camera_active' } });
  assert(getState().uiPhase === 'ACTIVE', 'camera_active transitions to ACTIVE');

  handleWSMessage({ type: 'state_update', payload: { state: 'image_capture' } });
  assert(getState().uiPhase === 'WASTE_DETECTED' && getActiveStageIndex(getState()) === 0, 'image_capture drives Stage 01 (WASTE DETECTED)');

  handleWSMessage({ type: 'state_update', payload: { state: 'classifying' } });
  assert(getState().uiPhase === 'CLASSIFYING' && getActiveStageIndex(getState()) === 1, 'classifying drives Stage 02 (AI CLASSIFICATION)');

  handleWSMessage({
    type: 'classification_update',
    waste_name: 'Aluminum Soda Can',
    category: 'glass_metal',
    confidence: 0.94,
    reason: 'Metal beverage can',
    is_hazardous: false,
    requires_manual_review: false,
    bin_id: 'glass_metal',
  });
  handleWSMessage({
    type: 'state_update',
    payload: { state: 'servo_opening', context: { target_bin: 'glass_metal' } },
  });
  assert(
    getState().uiPhase === 'BIN_OPENING' &&
      getActiveStageIndex(getState()) === 2 &&
      getState().sortingProgress.targetBin === 'glass_metal',
    'servo_opening drives Stage 03 (BIN OPENING) with targetBin = glass_metal',
  );

  handleWSMessage({
    type: 'state_update',
    payload: { state: 'awaiting_deposit', context: { target_bin: 'glass_metal' } },
  });
  assert(
    getState().uiPhase === 'AWAITING_DEPOSIT' &&
      getActiveStageIndex(getState()) === 3 &&
      getState().sortingProgress.depositStatus === 'pending' &&
      !getState().sortingSuccess,
    'awaiting_deposit enters Stage 04 with pending status (never pre-confirmed)',
  );

  // Unconfirmed deposit test: lid_closing with deposit_confirmed = false
  handleWSMessage({
    type: 'state_update',
    payload: {
      state: 'lid_closing',
      context: { target_bin: 'glass_metal', deposit_confirmed: false, deposit_status: 'unconfirmed' },
    },
  });
  assert(
    getState().uiPhase === 'BIN_CLOSING' &&
      getState().sortingProgress.depositStatus === 'unconfirmed' &&
      !getState().sortingSuccess,
    'Unconfirmed deposit marks Stage 04 as unconfirmed warning and suppresses success overlay',
  );

  // Unavailable deposit test: lid_closing with deposit_confirmed = null
  handleWSMessage({
    type: 'state_update',
    payload: { state: 'lid_closing', context: { target_bin: 'glass_metal', deposit_confirmed: null } },
  });
  assert(
    getState().sortingProgress.depositStatus === 'unavailable' && !getState().sortingSuccess,
    'Missing deposit confirmation marks Stage 04 as unavailable (never falsely confirmed)',
  );

  // Confirmed deposit test
  handleWSMessage({
    type: 'state_update',
    payload: {
      state: 'lid_closing',
      context: { target_bin: 'glass_metal', deposit_confirmed: true, deposit_status: 'confirmed' },
    },
  });
  assert(
    getState().sortingProgress.depositStatus === 'confirmed' &&
      getState().classificationResult?.wasteName === 'Aluminum Soda Can',
    'Confirmed deposit marks Stage 04 confirmed and retains detected waste until cycle finishes',
  );

  // ── TEST GROUP 9: Voiceover Hold, 5s Return-to-Idle & Approach Cancel ──
  console.log('\n9. Completion Voiceover Lock, 5s Return-to-Idle & Approach Cancellation:');

  handleWSMessage({ type: 'sorting_success', payload: { target_bin: 'glass_metal' } });
  assert(
    getState().uiPhase === 'COMPLETED' && getState().sortingSuccess && getState().voiceoverPlaying,
    'sorting_success transitions to COMPLETED and locks voiceoverPlaying',
  );

  // Backend sends idle while voiceover is still playing — must NOT dismiss COMPLETED!
  handleWSMessage({ type: 'state_update', payload: { state: 'idle' } });
  assert(
    getState().uiPhase === 'COMPLETED' && getState().sortingSuccess,
    'Backend idle transition during active voiceover does NOT prematurely interrupt completion screen',
  );

  // Voiceover finishes -> enters RETURNING_TO_IDLE and clears detected waste
  dispatch({ type: 'CLEAR_SORTING_SUCCESS' });
  assert(
    getState().uiPhase === 'RETURNING_TO_IDLE' &&
      getState().classificationResult === null &&
      !getState().sortingSuccess &&
      !getState().voiceoverPlaying,
    'After voiceover completes, detected waste clears and uiPhase enters RETURNING_TO_IDLE (5s countdown)',
  );

  // If a new approach occurs during the 5s countdown, countdown cancels and kiosk stays ACTIVE
  handleWSMessage({ type: 'state_update', payload: { state: 'person_detected' } });
  assert(
    getState().uiPhase === 'APPROACH_DETECTED',
    'New approach during RETURNING_TO_IDLE cancels 5s countdown and keeps kiosk active',
  );
  // Even if an expired return action fires spuriously, it must not override active kiosk
  dispatch({ type: 'RETURN_TO_IDLE_EXPIRED' });
  assert(
    getState().uiPhase === 'APPROACH_DETECTED',
    'Expired timer guard never interrupts active approach/sorting',
  );

  // Complete a cycle and test 5s timer transition to IDLE cleanly
  handleWSMessage({ type: 'state_update', payload: { state: 'idle' } });
  assert(getState().uiPhase === 'RETURNING_TO_IDLE', 'Idle after interaction enters RETURNING_TO_IDLE');
  dispatch({ type: 'RETURN_TO_IDLE_EXPIRED' });
  assert(
    getState().uiPhase === 'IDLE' && RETURN_TO_IDLE_DELAY_MS === 5000,
    'After 5000ms inactivity in RETURNING_TO_IDLE, uiPhase restores full-screen IDLE',
  );

  // ── TEST GROUP 10: System Health, Manual Review, Error & IST Date ─────
  console.log('\n10. System Health Levels, Manual Review, Error & IST Date:');

  let healthState = createInitialState();
  assert(getSystemHealthLevel(healthState) === 'offline', 'Disconnected WS + unreachable backend reports OFFLINE');

  healthState = appReducer(healthState, { type: 'SET_WS_CONNECTED', payload: true });
  healthState = appReducer(healthState, {
    type: 'SET_SYSTEM_STATUS',
    payload: { backendReachable: true, cameraAvailable: false },
  });
  assert(getSystemHealthLevel(healthState) === 'degraded', 'Online WS with unavailable camera reports DEGRADED');

  healthState = appReducer(healthState, {
    type: 'SET_SYSTEM_STATUS',
    payload: { backendReachable: true, cameraAvailable: true },
  });
  assert(getSystemHealthLevel(healthState) === 'online', 'WS connected + backend reachable + camera available reports ONLINE');

  resetStoreForTests();
  handleWSMessage({
    type: 'state_update',
    payload: { state: 'manual_review' },
  });
  assert(getState().uiPhase === 'MANUAL_REVIEW', 'manual_review maps to MANUAL_REVIEW phase');

  handleWSMessage({
    type: 'state_update',
    payload: { state: 'error', context: { error_message: 'Servo channel 0 fault' } },
  });
  assert(
    getState().uiPhase === 'ERROR' && getState().errorMessage === 'Servo channel 0 fault',
    'error state surfaces backend error_message in ERROR phase',
  );

  // Classification timeouts must NOT surface on the frontend UI
  resetStoreForTests();
  handleWSMessage({ type: 'state_update', payload: { state: 'classifying' } });
  handleWSMessage({
    type: 'error',
    payload: { error_code: 'AI_CLASSIFICATION_FAILED', message: 'Cloud Run request timed out after 15.0s', recoverable: true },
  });
  handleWSMessage({ type: 'state_update', payload: { state: 'camera_active' } });
  assert(
    getState().uiPhase === 'ACTIVE' &&
      getState().classificationWarning === null &&
      getState().errorMessage === null,
    'Classification timeout is suppressed from frontend warnings and errors',
  );

  // Non-timeout recoverable AI classification failure when returning from CLASSIFYING -> CAMERA_ACTIVE
  resetStoreForTests();
  handleWSMessage({ type: 'state_update', payload: { state: 'classifying' } });
  handleWSMessage({
    type: 'error',
    payload: { error_code: 'AI_CLASSIFICATION_FAILED', message: 'Cloud Run returned HTTP 503', recoverable: true },
  });
  handleWSMessage({ type: 'state_update', payload: { state: 'camera_active' } });
  assert(
    getState().uiPhase === 'ACTIVE' && getState().classificationWarning === 'Cloud Run returned HTTP 503',
    'Recoverable AI failure preserves classificationWarning across immediate CAMERA_ACTIVE fallback',
  );
  handleWSMessage({ type: 'state_update', payload: { state: 'image_capture' } });
  assert(
    getState().classificationWarning === null,
    'Next item capture clears previous classificationWarning cleanly',
  );

  const istKey = getIstDateKey(new Date('2026-11-26T18:45:00Z'));
  assert(istKey === '2026-11-27', `IST midnight rollover shifts UTC 18:45 to next IST date (got ${istKey})`);

  // ── TEST GROUP 11: Audio Priority, Persistent Element & Fallback ──────
  console.log('\n11. Audio Priority, Persistent Element & Triple-Tier Fallback:');

  const origAudio11 = (globalThis as any).Audio;
  const origFetch11 = (globalThis as any).fetch;
  try {
    (globalThis as any).fetch = async () => ({
      ok: true,
      json: async () => ({ status: 'completed', completed: true }),
    });
    let ctorCount = 0;
    const playedSrcs: string[] = [];
    let latestAudioInstance: any = null;

    (globalThis as any).Audio = class PersistentTestAudio {
      volume = 1;
      muted = false;
      preload = 'auto';
      src = '';
      currentTime = 0;
      onended: (() => void) | null = null;
      onerror: ((e: unknown) => void) | null = null;
      onplaying: (() => void) | null = null;
      onstalled: (() => void) | null = null;

      constructor(src: string) {
        ctorCount += 1;
        this.src = src;
        latestAudioInstance = this;
      }

      load() {}

      play() {
        playedSrcs.push(this.src);
        this.onplaying?.();
        return Promise.resolve();
      }

      pause() {}
    };

    cancelSpeech();
    resetAnnouncementGuard();

    // 1) Start completion speech and attempt lower-priority deposit announcement
    let completionResolved = false;
    announceCompletion(
      msg1Ref(),
      () => {
        completionResolved = true;
      },
      'tx-prio-completion',
    );
    await new Promise((r) => setTimeout(r, 15));

    announceDeposit('Recyclable', 'tx-prio-stray-deposit');
    const prioState = getAudioManagerState();
    const diags = getAudioDiagnostics();
    assert(
      prioState.activePriority === 'completion' &&
        diags.some((d) => d.status === 'ignored_priority' && d.priority === 'instruction'),
      'Lower-priority deposit instruction is rejected without interrupting active completion speech',
    );

    // Finish completion audio cleanly via onended on persistent element
    latestAudioInstance?.onended?.();
    assert(completionResolved, 'Completion callback resolves after persistent Audio onended');

    // 2) Second playback reuses the exact same persistent Audio instance (ctorCount stays 1)
    announceDeposit('Glass and Metal', 'tx-prio-reuse-deposit');
    await new Promise((r) => setTimeout(r, 15));
    assert(
      ctorCount === 1 && playedSrcs.length >= 2 && playedSrcs[1].includes('deposit_glass_metal.mp3'),
      'Audio manager reuses a single persistent HTMLAudioElement across announcements',
    );

    // 3) Emergency preempts active lower-priority instruction
    announceEmergency('Emergency! Lid obstructed.', 'tx-emergency-1');
    const emergencyImmediatePriority = getAudioManagerState().activePriority;
    await new Promise((r) => setTimeout(r, 15));
    assert(
      emergencyImmediatePriority === 'emergency' &&
        getAudioDiagnostics().some((d) => d.priority === 'emergency' && d.transport === 'host_audio'),
      'Emergency announcement preempts lower-priority instruction cleanly',
    );
    cancelSpeech();

    // 4) Host fallback failure cascades to SpeechSynthesis and resolves completion cleanly
    (globalThis as any).Audio = class FailingAudio {
      volume = 1;
      muted = false;
      preload = 'auto';
      src = '';
      currentTime = 0;
      onended: (() => void) | null = null;
      onerror: ((e: unknown) => void) | null = null;
      constructor(src: string) {
        this.src = src;
      }
      play() {
        return Promise.reject(new Error('decode-error'));
      }
      pause() {}
    };
    (globalThis as any).fetch = async () => ({
      ok: false,
      status: 500,
      json: async () => ({ status: 'error', completed: false }),
    });

    spokenUtterances = [];
    resetAnnouncementGuard();
    let tripleFallbackDone = false;
    announceCompletion(
      msg1Ref(),
      () => {
        tripleFallbackDone = true;
      },
      'tx-triple-fallback',
    );
    await new Promise((r) => setTimeout(r, 40));
    assert(
      spokenUtterances.length === 1 && spokenUtterances[0].text === msg1Ref().voiceText,
      'When browser Audio and host /api/audio/play both fail, SpeechSynthesis tertiary fallback triggers',
    );
    spokenUtterances[0]?.onend?.();
    assert(tripleFallbackDone, 'Tertiary SpeechSynthesis fallback cleanly settles completion callback');

    // 5) Muting mid-completion still releases overlay after min display window
    cancelSpeech();
    resetAnnouncementGuard();
    spokenUtterances = [];
    let mutedSettlementDone = false;
    announceCompletion(
      msg1Ref(),
      () => {
        mutedSettlementDone = true;
      },
      'tx-mute-mid-completion',
    );
    await new Promise((r) => setTimeout(r, 20));
    setVoiceEnabled(false);
    await new Promise((r) => setTimeout(r, 2600));
    assert(
      mutedSettlementDone,
      'Muting voice mid-completion safely settles completion callback instead of hanging overlay',
    );
    setVoiceEnabled(true);
  } finally {
    cancelSpeech();
    if (origAudio11 === undefined) delete (globalThis as any).Audio;
    else (globalThis as any).Audio = origAudio11;
    if (origFetch11 === undefined) delete (globalThis as any).fetch;
    else (globalThis as any).fetch = origFetch11;
  }

  // ── TEST GROUP 12: 3-Bin WS Routing, Daily Stats & Voice Pacing ──
  console.log('\n12. 3-Bin WebSocket Routing, Daily Stats & Calm Voice Sequencing:');
  resetStoreForTests();
  cancelSpeech();
  resetAnnouncementGuard();
  spokenUtterances = [];

  handleWSMessage({
    type: 'daily_stats',
    payload: {
      glass_metal_count: 2,
      recyclable_count: 3,
      non_recyclable_count: 1,
    },
  });
  assert(
    getState().dailyStats.nonRecyclable === 1 && getState().dailyStats.totalItems === 6,
    'WS daily_stats preserves nonRecyclable count and includes it in totalItems',
    `got nonRecyclable=${getState().dailyStats.nonRecyclable}, total=${getState().dailyStats.totalItems}`,
  );

  handleWSMessage({
    type: 'classification_result',
    payload: {
      waste_name: 'Greasy Paper Napkin',
      category: 'non_recyclable',
      confidence: 0.96,
      reason: 'Soiled non-recyclable waste',
      is_hazardous: false,
      requires_manual_review: false,
      bin_id: 'non_recyclable',
    },
  });
  handleWSMessage({
    type: 'state_change',
    payload: {
      state: SystemState.ServoOpening,
      context: { target_bin: 'non_recyclable' },
    },
  });
  assert(
    spokenUtterances.some((u) => u.text === 'Please deposit in the Non-Recyclable bin.') &&
      spokenUtterances.every((u) => u.rate <= 0.9),
    'WS ServoOpening for non_recyclable announces Non-Recyclable bin at calm speech rate (<= 0.9)',
    `got texts=${JSON.stringify(spokenUtterances.map((u) => ({ t: u.text, r: u.rate })))}`,
  );

  // Deposit instruction should NOT be cut off mid-sentence if sorting_success arrives while instruction is playing
  cancelSpeech();
  resetAnnouncementGuard();
  spokenUtterances = [];
  announceDeposit('Non-Recyclable', 'tx-seq-1');
  assert(spokenUtterances.length === 1, 'Deposit instruction starts playing first');
  let completionStartedEarly = false;
  announceCompletion(
    msg1Ref(),
    () => {},
    'tx-seq-comp-1',
  );
  // Immediately after calling announceCompletion, the active deposit instruction must NOT be canceled mid-word
  completionStartedEarly = spokenUtterances.length > 1;
  assert(
    !completionStartedEarly,
    'announceCompletion defers instead of cutting off active deposit instruction mid-sentence',
  );
  // Once the deposit instruction finishes (onend), the completion voiceover starts cleanly
  spokenUtterances[0]?.onend?.();
  await new Promise((r) => setTimeout(r, 300));
  assert(
    spokenUtterances.length === 2 && spokenUtterances[1].text === msg1Ref().voiceText,
    'Completion voiceover starts cleanly after deposit instruction finishes',
  );

  resetStoreForTests();

  console.log(`\n=== SUMMARY: ${passCount} PASSED, ${failCount} FAILED ===\n`);
  if (failCount > 0) {
    process.exit(1);
  }
}

runTests().catch((e) => {
  console.error(e);
  process.exit(1);
});
