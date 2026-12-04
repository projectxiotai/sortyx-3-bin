> **Documentation refresh note (dependency/config consistency):** This file remains a static audit snapshot and does **not** add new runtime measurements. It has been updated to reflect current repository state where relevant: Cloud Run-based AI classification (not direct Gemini client integration), three-bin categories (glass_metal, ecyclable, 
on_recyclable), Vite + TypeScript frontend tooling (no React runtime dependency declared), and current dependency manifests/lockfiles. Findings that depend on on-device measurement still require validation on the target Raspberry Pi.
# Sortyx Raspberry Pi 5 Technical Audit

## Executive summary

This is a static, read-only audit of the repository. No source code was changed for the audit. It did not run on a Raspberry Pi 5, and it establishes no measured FPS, latency, CPU, memory, temperature, or hardware reliability result. Findings below distinguish code-confirmed behavior from impact that still depends on runtime conditions.

The strongest static risks are:

1. Sensitive hardware/camera endpoints and WebSockets have no authentication in the inspected FastAPI code. Deployment scripts bind services on all interfaces, so network exposure is conditional on deployment/firewall configuration.
2. The sorting workflow can record a deposit as confirmed after the physical checks fail; an existing test explicitly expects that result.
3. Synchronous hardware, database and recovery calls occur in async paths and can block the event loop during slow operations.
4. Hardware readiness can be overstated, while servo operations can race when requests overlap.
5. Camera retry, WebSocket cleanup, and media preloading can cause avoidable work; their real Pi impact needs measurement.

## Scope and evidence

Reviewed backend application and tests, frontend source and build configuration, dependency manifests, documentation, configuration, startup scripts, and deployment/autostart files. The audit was read-only; it did not inspect a live Raspberry Pi, exercise hardware, run browser profiling, install or resolve Pi dependencies, or verify deployed network access.

The working tree already contained unrelated changes at audit start. The earlier test run in this session used the Windows Python 3.12.10 environment before it was removed: **140 tests passed**, with six dependency deprecation warnings and pending-async-task logging during shutdown. `pip check` reported no broken requirements in that Windows environment. These results do not certify Raspberry Pi compatibility. Bash syntax validation could not run because Bash was unavailable in the Windows/WSL environment.

## Report 1 â€” Technology stack discovery

Versions below are declared requirements unless specifically marked as an observed local version. A `>=` or caret range is not a resolved version.

| Category | Technology and version evidence | Use |
|---|---|---|
| Language/runtime | Python; docs specify 3.11+ and recommend 3.12. Windows environment observed before removal: Python 3.12.10. Raspberry Pi OS/Python actually installed on the target: **unknown**. | FastAPI backend, hardware integration, services and tests. |
| Backend | FastAPI `>=0.115.6`; Uvicorn standard extras `>=0.34.0`; `python-multipart >=0.0.20`; Pydantic `>=2.11.7`; `pydantic-settings >=2.7.1`. | REST, WebSocket, schema validation, configuration and ASGI serving. |
| Camera/CV | NumPy `>=1.26.4,<2.0.0` (capped: MediaPipe 0.10.x requires NumPy 1.x); `opencv-python-headless >=4.10.0.84,<6.0.0`; MediaPipe `>=0.10.14,<0.11.0` in both manifests with an ARM architecture marker in the shared manifest. | Image arrays, capture/preview, hand tracking. MediaPipe availability on the target Pi must be verified. |
| Cloud/data/network | `supabase >=2.10.0,<3.0.0`, `requests >=2.32.3,<3.0.0`, `httpx >=0.28.1,<1.0.0`, `websockets >=14.1,<18.0.0`, `python-dotenv >=1.0.1,<2.0.0`, `PyYAML >=6.0.2,<7.0.0`. | Supabase persistence, Cloud Run classification requests, networking/config support. |
| Raspberry Pi hardware | `rpi-lgpio >=0.6,<1.0.0`, `gpiod >=2.2.2,<3.0.0`, `smbus2 >=0.5.0,<1.0.0`, Adafruit ServoKit `>=1.3.18,<2.0.0`, Adafruit PCA9685 `>=3.4.17,<4.0.0`. | GPIO/sensors, I2C and PCA9685 servo control. Root hardware scripts also import `lgpio`; the installed package providing that module is not demonstrated by the manifest/setup combination. |
| Windows-only | `pygrabber >=0.2,<1.0.0`, `comtypes >=1.4.8,<2.0.0`, conditional on Windows. | Windows camera-device enumeration. Not evidence of Pi dependencies. |
| Python tests | `pytest >=8.3.4,<10.0.0`, `pytest-asyncio >=0.24.0,<2.0.0`. | Backend tests. Included in the general requirements, so they are not separated into a dev-only manifest. |
| Frontend | `frontend/package.json` declares `typescript` and `vite` dev dependencies (Vite + TypeScript SPA). `frontend/package-lock.json` resolves the current toolchain (including Vite/esbuild packages) but does not by itself prove installed versions on a target device. | Kiosk dashboard UI, state/screens/components, API/WebSocket clients, and frontend build tooling (`tsc --noEmit && vite build`). |
| Browser/deployment | Chromium is searched by the kiosk launcher; Node/npm, Vite, systemd, Raspberry Pi OS, I2C and Linux shell are referenced by scripts/docs. Actual Pi model, OS release, browser version, hardware acceleration and service configuration are not verified. | Local kiosk and service startup. `setup_and_run.sh` starts the Vite development server; systemd uses a separate frontend service. |
| External services | Supabase and a Cloud Run classification endpoint are represented in code/config/docs. The codebase now consistently uses the Cloud Run classification endpoint/provider settings; legacy Gemini naming may remain in some identifiers or historical artifacts. | Cloud persistence and AI classification. No live service was contacted for this audit. |
| CI/containerization | No common CI workflow or Docker/Compose manifest was found in the repository inventory. | No repository evidence that tests/builds/deploys are automatically run or containerized. `backend/pytest.ini` configures pytest only. |

Dependency evidence: [shared Python requirements](../backend/requirements.txt#L1), [Pi requirements](../backend/requirements-rpi.txt#L1), [frontend package manifest](../frontend/package.json#L12), [frontend lockfile](../frontend/package-lock.json#L1), [frontend Vite config](../frontend/vite.config.ts#L1). The Pi requirements inherit the shared manifest, then add Pi-specific dependencies. The shared and Pi manifests both constrain MediaPipe. Python requirements are minimum ranges rather than a lock/resolved target; Pi resolution remains unverified. Frontend manifest entries for `@babel/core`, `@babel/preset-react` and `@babel/preset-typescript` do not appear directly used by inspected source/config; confirm whether other tooling needs them before considering removal.

The frontend lockfile is the only lockfile found; it records npm resolutions and integrity metadata but does not prove packages are currently installed. No Python lockfile, Dockerfile/Compose definition, or common CI workflow was found. The asset inventory includes `frontend/public/ads/1.mp4`, but the screensaver's hard-coded `/assets/SortyxLogo.jpg` URL does not match the source-imported logo location.

## Report 2 â€” Architecture and execution flow

```text
Chromium kiosk
  â””â”€ Kiosk dashboard UI (Vite-served frontend)
      â”œâ”€ REST polling / camera controls â”€â”€â”€â”€â”€â”€â”€â”€â”€â”
      â”œâ”€ WebSocket state/events â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”¤
      â””â”€ MJPEG camera preview <â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”¤
                                                  v
FastAPI / Uvicorn
  â”œâ”€ startup creates camera, services, state machine and hardware abstractions
  â”œâ”€ camera capture thread -> latest frames -> resize/encode -> preview endpoint
  â”œâ”€ hand tracking / image processing -> classification request to Cloud Run
  â”œâ”€ sorting state machine -> classification -> bin selection
  â”œâ”€ deposit workflow -> ultrasonic/weight checks -> servo open/close
  â”œâ”€ GPIO/HX711 sensors; I2C/PCA9685 ServoKit
  â”œâ”€ Supabase event/status persistence and offline queue
  â””â”€ state notifications -> sequential WebSocket broadcasts
```

The frontend dashboard uses TypeScript UI/state modules and consumes REST plus WebSocket updates; camera status and bin state are polled. The camera path uses a latest-frame capture strategy and the preview is resized/rate-limited. Classification and hand tracking are separate from the displayed stream, though they share camera/image resources. The backend sorting state machine invokes sensor checks and servo actions, and emits state/event updates to the frontend. Supabase writes record workflow events; a volatile in-memory queue is used on some failure paths.

Source anchors: [backend startup](../backend/app/main.py#L1), [API routes](../backend/app/api/routes.py#L1), [state machine](../backend/app/state_machine/machine.py#L1), [sorting service](../backend/app/services/sorting_service.py#L1), [camera service](../backend/app/services/camera_service.py#L1), [frontend root](../frontend/src/App.tsx#L1), [dashboard](../frontend/src/screens/ActiveDashboard.tsx#L1), [frontend state](../frontend/src/state/AppStateContext.tsx#L1), [Pi setup](../setup_and_run.sh#L1).

## Report 3 â€” Evidence-based findings

### F-01 â€” Sensitive API and WebSocket actions lack authentication

- **Severity/category:** High, conditional network exposure / security.
- **File, function, line:** [routes.py](../backend/app/api/routes.py#L118) camera selection/reconnect and image routes; additional sensitive route groups start at lines 222, 322, and 384. [main.py](../backend/app/main.py#L213) WebSocket endpoint.
- **Evidence/root cause:** The reviewed routes and WebSocket accept requests without authentication dependencies. An HMAC helper exists in [security.py](../backend/app/core/security.py#L145) but is not wired into those routes. CORS is not authorization.
- **Impact:** If reachable by untrusted clients, camera images and hardware controls (including servo/emergency actions and calibration) can be accessed or invoked.
- **Recommendation/benefit/risk:** Authenticate and authorize sensitive REST and WebSocket actions; restrict network exposure and use TLS. This adds credential lifecycle and frontend integration requirements.
- **Validation:** Verify unauthenticated calls are rejected and authorized roles are scoped; inspect listening interfaces/firewall on the intended Pi.
- **Certainty:** Missing route-level auth is code-confirmed; actual reachability depends on deployment.

### F-02 â€” Failed physical deposit checks can be recorded as success

- **Severity/category:** Medium, workflow integrity/reliability.
- **File, function, line:** [sorting_service.py](../backend/app/services/sorting_service.py#L661), `_step_awaiting_deposit`; corroborating test [test_system_integration.py](../backend/tests/test_system_integration.py#L498).
- **Evidence/root cause:** After physical checks fail, the workflow sets `confirmed = True` and proceeds to a `DEPOSIT_CONFIRMED` event/success path. An existing integration test asserts this behavior despite describing the deposit as unconfirmed.
- **Impact:** False transaction records, success overlays and statistics; the system may report a completed disposal without sensing a deposit.
- **Recommendation/benefit/risk:** Preserve an unconfirmed outcome if every sensor check fails while still performing safe lid closure. This changes current test-enshrined behavior and may increase incomplete/uncertain records.
- **Validation:** Keep sensor readings false through all polls; assert safe closure, unconfirmed status, and no success event/overlay.
- **Certainty:** Code-confirmed; physical consequences depend on deployed sensor configuration.

### F-03 â€” Blocking I/O runs inside async workflows

- **Severity/category:** Medium, backend latency/concurrency.
- **File, function, line:** [sorting_service.py](../backend/app/services/sorting_service.py#L610), [ultrasonic_service.py](../backend/app/services/ultrasonic_service.py#L131), [supabase_service.py](../backend/app/services/supabase_service.py#L192), [pca9685.py](../backend/app/hardware/pca9685.py#L166).
- **Evidence/root cause:** Async workflow handlers invoke synchronous ultrasonic reads, synchronous Supabase `.execute()` calls, `time.sleep` retries and a blocking I2C-recovery subprocess (up to 10 seconds). The ultrasonic read can busy-wait to its timeout.
- **Impact:** During sensor stalls, slow network/database calls or I2C faults, unrelated API/WebSocket/camera work can be delayed by event-loop blockage.
- **Recommendation/benefit/risk:** Offload blocking calls to bounded workers or adopt async clients; preserve serialized access to hardware. Worker limits, cancellation semantics and hardware locks need careful design.
- **Validation:** On Pi 5, inject sensor timeouts, delayed DB responses and I2C failures; record event-loop lag and p95/p99 API/WebSocket latency.
- **Certainty:** Blocking call sites are confirmed; magnitude on target hardware is unmeasured.

### F-04 â€” Offline event queue is volatile/unbounded and retry gaps lose updates

- **Severity/category:** Medium, persistence/reliability.
- **File, function, line:** [supabase_service.py](../backend/app/services/supabase_service.py#L44), [sorting_service.py](../backend/app/services/sorting_service.py#L618).
- **Evidence/root cause:** The queue is an in-memory dictionary without a bound, so restart loses queued writes and prolonged outages can grow memory use. Client setup failure has no demonstrated reconnect path in periodic flush. Some post-insert update failures return false without queueing the failed status update; workflow callers generally ignore that result.
- **Impact:** Lost events/status transitions, stale transaction records, or memory growth during extended outages.
- **Recommendation/benefit/risk:** Use a bounded durable outbox, reconnect with backoff, and retry status updates by stable event ID. This adds local storage, wear, replay/idempotency and migration concerns.
- **Validation:** Test offline startup/recovery, restart with queued events, and failed updates after successful inserts; verify eventual consistent status.
- **Certainty:** Queue and retry behavior are code-confirmed; outage frequency is unknown.

### F-05 â€” Servo operations can race

- **Severity/category:** Medium, hardware safety/reliability.
- **File, function, line:** [servo_service.py](../backend/app/services/servo_service.py#L72), [pca9685.py](../backend/app/hardware/pca9685.py#L261).
- **Evidence/root cause:** `open_bin` checks active-bin state, then awaits before setting it, permitting concurrent calls to pass. The controller lock protects one actuation path, but the service calls smooth movement without the same serialization.
- **Impact:** Overlapping servo movement, inconsistent active-bin bookkeeping, or multiple lids open if concurrent manual/workflow requests occur.
- **Recommendation/benefit/risk:** Serialize open/close/emergency operations through one service-level lock and define priority for emergency close. Commands may queue behind a current movement.
- **Validation:** Issue concurrent commands for separate bins and verify only one movement proceeds at a time and emergency close has deterministic priority.
- **Certainty:** Race is code-confirmed; occurrence depends on concurrent requests.

### F-06 â€” Hardware readiness/status can report a simulated device as connected

- **Severity/category:** Medium, observability/reliability.
- **File, function, line:** [startup_validator.py](../backend/app/hardware/startup_validator.py#L206), [main.py](../backend/app/main.py#L54), [pca9685.py](../backend/app/hardware/pca9685.py#L84), [routes.py](../backend/app/api/routes.py#L64).
- **Evidence/root cause:** Missing I2C is a warning; preflight validity is based on no failed steps and startup blocks only pin conflicts. PCA9685 initialization failure falls back to simulation. `/api/status` derives `servo_connected` from the application simulation setting rather than actual controller connectivity; `/api/health` is static.
- **Impact:** A physically nonfunctional system can appear healthy/ready, delaying fault detection.
- **Recommendation/benefit/risk:** Report actual controller connectivity and distinguish ready, degraded and simulation states; gate physical-ready status on required hardware checks. Strict readiness can reduce availability when optional hardware is absent.
- **Validation:** Run physical mode without PCA9685/I2C and assert health/status report disconnected or degraded.
- **Certainty:** Code-confirmed.

### F-07 â€” A slow WebSocket client can delay state transitions

- **Severity/category:** Medium, backend responsiveness.
- **File, function, line:** [websocket.py](../backend/app/api/websocket.py#L37), [machine.py](../backend/app/state_machine/machine.py#L110), [main.py](../backend/app/main.py#L98).
- **Evidence/root cause:** Broadcast awaits each client sequentially without a timeout; state transitions await listeners, whose listener awaits broadcast. Connections are uncapped.
- **Impact:** A slow/non-reading client may delay state transitions and other clients; resource use can grow with connection count.
- **Recommendation/benefit/risk:** Use bounded per-client queues, send timeouts and connection limits. Slow clients may drop updates or be disconnected.
- **Validation:** Connect a client that stops reading and measure transition latency and delivery to a healthy client.
- **Certainty:** Code path confirmed; network behavior is client-dependent.

### F-08 â€” Camera stream retry can loop indefinitely

- **Severity/category:** Medium, frontend/network/CPU.
- **File, function, line:** [CameraFeed.tsx](../frontend/src/components/CameraFeed.tsx#L229).
- **Evidence/root cause:** Image errors schedule a retry after 1.5 seconds by changing the key/remounting the image. Retry timer is not retained/canceled; a permanently unavailable stream repeats requests and UI churn.
- **Impact:** Persistent requests and React/browser work when camera is absent or unstable.
- **Recommendation/benefit/risk:** Add bounded backoff or a circuit breaker and cancel pending retry on recovery/unmount. Recovery may be slower if the cap is too conservative.
- **Validation:** Keep the stream unavailable for several minutes; measure request rate and verify retry stops/backoff behaves as intended.
- **Certainty:** Retry loop is code-confirmed; Pi load impact unmeasured.

### F-09 â€” WebSocket cleanup can schedule reconnect after teardown

- **Severity/category:** Lowâ€“Medium, frontend resource lifecycle.
- **File, function, line:** [useWebSocket.ts](../frontend/src/hooks/useWebSocket.ts#L286).
- **Evidence/root cause:** Cleanup clears the current timer and closes the socket, but `onclose` schedules a reconnect unconditionally. StrictMode is enabled, so development mount/cleanup can exercise this path.
- **Impact:** Unneeded connection/timer after unmount, particularly during remount or shutdown.
- **Recommendation/benefit/risk:** Track disposed state or detach handlers before close. Ensure reconnect still works after genuine network failure.
- **Validation:** Force unmount/StrictMode cleanup and confirm no later connection attempt; separately test network reconnect.
- **Certainty:** Code-confirmed.

### F-10 â€” Partial WebSocket weight updates can erase telemetry

- **Severity/category:** Medium, UI state/reliability.
- **File, function, line:** [useWebSocket.ts](../frontend/src/hooks/useWebSocket.ts#L99), [AppStateContext.tsx](../frontend/src/state/AppStateContext.tsx#L150).
- **Evidence/root cause:** Missing fill percentage becomes zero; omitted load-cell connection status defaults to false; reducer treats those synthesized defaults as present and overwrites prior values.
- **Impact:** Temporary display of zero fill or disconnected hardware after partial messages.
- **Recommendation/benefit/risk:** Preserve absent fields in partial updates; do not manufacture a status value. Requires clear message schemas.
- **Validation:** Send messages containing only weight fields and verify unrelated bin telemetry remains unchanged.
- **Certainty:** Code-confirmed.

### F-11 â€” Idle video and effects may consume resources before/while visible

- **Severity/category:** Medium, browser decode/GPU/memory; impact uncertain.
- **File, function, line:** [AdScreensaver.tsx](../frontend/src/components/AdScreensaver.tsx#L79), [AdScreensaver.module.css](../frontend/src/styles/AdScreensaver.module.css#L121).
- **Evidence/root cause:** Video is mounted with autoplay/preload while initially hidden; JavaScript pauses it when hidden, but preload can still fetch. When shown, backdrop filters and perpetual animations also render.
- **Impact:** Possible network transfer, decode, GPU/CPU load or memory use on a constrained browser.
- **Recommendation/benefit/risk:** Consider `preload="none"`/metadata or mounting only when needed; avoid removing effects without measurement. Delayed first display may result.
- **Validation:** On the target Pi Chromium, inspect media requests, decode/CPU/GPU/memory and playback smoothness in visible and hidden states.
- **Certainty:** Behavior is code-confirmed; actual browser resource cost is uncertain.

### F-12 â€” Unvalidated image URLs from WebSocket data reach `<img src>`

- **Severity/category:** Low, privacy/network boundary.
- **File, function, line:** [useWebSocket.ts](../frontend/src/hooks/useWebSocket.ts#L139), [DetectedWastePanel.tsx](../frontend/src/components/DetectedWastePanel.tsx#L69).
- **Evidence/root cause:** `image_url`/`frozen_image_url` values flow from messages to image sources without origin validation.
- **Impact:** If untrusted messages can supply URLs, the kiosk may make third-party requests, disclosing its network address or enabling tracking. This is not evidence of script execution.
- **Recommendation/benefit/risk:** Restrict URLs to same-origin paths or an explicit trusted-origin allowlist; account for valid deployment asset origins.
- **Validation:** Supply an unexpected external URL and confirm no request is made.
- **Certainty:** Data flow confirmed; exploitability depends on who can send WebSocket messages.

### F-13 â€” Dashboard rerenders on shared context updates

- **Severity/category:** Lowâ€“Medium, frontend CPU; likely modest for current UI.
- **File, function, line:** [AppStateContext.tsx](../frontend/src/state/AppStateContext.tsx#L218), [useCurrentTime.ts](../frontend/src/hooks/useCurrentTime.ts#L8).
- **Evidence/root cause:** A shared context exposes broad state; bin polling runs every 10 seconds and maps a new array even for unchanged data. The header also updates its clock every second.
- **Impact:** Potential unnecessary consumer renders; no measured slowdown and no evidence the current UI is large enough for this to dominate.
- **Recommendation/benefit/risk:** Profile first; skip unchanged reducer updates or split/select context only if traces show cost. Complexity and memoization overhead may outweigh savings.
- **Validation:** Browser profiling (for example Performance/DevTools profiling) on Pi under idle and active sorting; correlate rendering work with CPU and frame pacing.
- **Certainty:** Allocation/update behavior confirmed; performance impact is suspected.

### F-14 â€” Setup automatically switches an existing `.env` from simulation to physical mode

- **Severity/category:** High, conditional hardware safety.
- **File, function, line:** [setup_and_run.sh](../setup_and_run.sh#L32), contrasted with [SETUP.md](SETUP.md#L121).
- **Evidence/root cause:** If `.env` exists and contains `SIMULATION_MODE=true`, setup replaces it with false; docs instruct keeping simulation enabled until wiring is verified.
- **Impact:** An installation step can enable physical actuation without verifying wiring/configuration.
- **Recommendation/benefit/risk:** Require explicit operator confirmation after documented wiring and safety checks; do not equate setup completion with hardware verification. This adds a manual setup step.
- **Validation:** Test fresh and existing `.env` cases; assert simulation remains enabled until an explicit physical-mode action.
- **Certainty:** Script behavior confirmed; actual hardware state is unknown.

### F-15 â€” Deployment binds services to all interfaces without proving access controls

- **Severity/category:** High, conditional network exposure/security.
- **File, function, line:** [run_backend.sh](../scripts/run_backend.sh#L19), [start_sortyx.sh](../start_sortyx.sh#L35), [start_sortyx.sh](../start_sortyx.sh#L57), [sortyx-backend.service](../deploy/systemd/sortyx-backend.service#L8).
- **Evidence/root cause:** Backend and frontend launch configurations use `0.0.0.0`; frontend launch may use Vite dev server or preview depending on script/service configuration. CORS is documented/configured for localhost but does not prevent non-browser clients or authorize hardware actions.
- **Impact:** Services may be reachable to the local network; combined with F-01 this raises unauthorized control/data risk. Actual reachability/firewall is unknown.
- **Recommendation/benefit/risk:** Bind loopback when local-only, or define firewall/TLS/auth boundaries for network access. Remote kiosk access may require explicit exposure.
- **Validation:** Inspect listening sockets/firewall on Pi and test endpoints from an untrusted network segment.
- **Certainty:** Bind configuration confirmed; exposure conditional.

### F-16 â€” Pi 5 support and dependency resolution are not established

- **Severity/category:** Medium, deployment/compatibility.
- **File, function, line:** [README.md](../README.md#L73), [SETUP.md](SETUP.md#L88), [requirements.txt](../backend/requirements.txt#L1), [requirements-rpi.txt](../backend/requirements-rpi.txt#L1).
- **Evidence/root cause:** README claims Pi 4/5, while detailed setup/wiring primarily specifies Pi 4 and Raspberry Pi OS Bookworm/Bullseye. Requirements are minimum ranges, not a Pi-tested lock. MediaPipe constraints differ by architecture and are repeated; the direct `lgpio` import in [test_weight_direct.py](../test_weight_direct.py#L24) is not clearly supplied by the apt/package declarations.
- **Impact:** A clean Pi 5 install may resolve incompatible/missing wheels or lack a directly imported GPIO module.
- **Recommendation/benefit/risk:** Validate a clean install on the exact Pi 5 OS/Python; record tested resolution, clarify direct `lgpio` provisioning and avoid upgrading ranges without compatibility tests. Pinning increases maintenance but improves reproducibility.
- **Validation:** Create a clean Pi environment, install each manifest, import all direct modules, run tests and exercise camera/GPIO/I2C/servos.
- **Certainty:** Manifest/document gaps confirmed; installation outcome unverified.

### F-17 â€” Setup documentation references paths not found in the inspected script inventory

- **Severity/category:** Medium, setup reliability.
- **File, function, line:** [SETUP.md](SETUP.md#L111), [sortyx.desktop](../autostart/sortyx.desktop#L4).
- **Evidence/root cause:** Guide references `scripts/install_pi.sh`, `scripts/diagnose_hardware.py`, `scripts/test_hardware_cli.py`, and `scripts/setup_service.sh`; those paths were not present in the inspected inventory. Desktop entry hardcodes `/home/pi/Sortyx2/start_sortyx.sh`.
- **Impact:** Following the guide may fail or use an incorrect install path.
- **Recommendation/benefit/risk:** Reconcile the guide with maintained scripts and make installation root configurable. Avoid removing steps until their intended behavior is mapped.
- **Validation:** Follow the guide from a clean clone on Pi 5 and verify every referenced path/command exists.
- **Certainty:** Mismatch in inspected repository inventory confirmed.

### F-18 â€” Kiosk/service assumes a particular graphical session

- **Severity/category:** Medium, deployment reliability.
- **File, function, line:** [sortyx-kiosk.service](../deploy/systemd/sortyx-kiosk.service#L3), [run_kiosk.sh](../scripts/run_kiosk.sh#L5), [install_autostart.sh](../autostart/install_autostart.sh#L20).
- **Evidence/root cause:** Systemd sets `DISPLAY=:0` and X11 `XAUTHORITY`, while launcher has separate Wayland detection/default runtime assumptions.
- **Impact:** Boot-to-kiosk may fail or launch in the wrong session for the installed OS/user.
- **Recommendation/benefit/risk:** Align the service with the actual desktop session and user; avoid assuming X11 or Wayland without checking the target image.
- **Validation:** Cold-boot target Pi under the configured user/session and verify kiosk recovery after browser/backend restart.
- **Certainty:** Configuration assumptions confirmed; target session unknown.

### F-19 â€” Documentation, setup and runtime provider paths conflict

- **Severity/category:** Medium, deployment/configuration.
- **File, function, line:** [README.md](../README.md#L128), [SETUP.md](SETUP.md#L45), [setup_and_run.sh](../setup_and_run.sh#L25), [run_kiosk.sh](../scripts/run_kiosk.sh#L34).
- **Evidence/root cause:** Setup script conditionally edits `.env` but does not create it or install Chromium; kiosk launcher only searches for a browser and prints a message if absent. Current docs and runtime configuration should use `AI_PROVIDER=CLOUD_RUN` and `CLOUD_RUN_ENDPOINT` (plus Supabase/device settings) rather than direct Gemini API credentials.
- **Impact:** Incomplete setup or wrong/missing AI provider credentials can prevent expected operation.
- **Recommendation/benefit/risk:** Document one provider setup and canonical environment-file/browser prerequisites; preserve secret handling.
- **Validation:** Use a clean Pi image and follow setup from clone to camera/classification/kiosk operation with no manual undocumented steps.
- **Certainty:** Script/document behavior confirmed; deployment configuration unknown.

### F-20 â€” Screensaver references a logo outside the public asset tree

- **Severity/category:** Low, frontend/deployment reliability.
- **File, function, line:** [AdScreensaver.tsx](../frontend/src/components/AdScreensaver.tsx#L7), [Header.tsx](../frontend/src/components/Header.tsx#L4).
- **Evidence/root cause:** The screensaver requests `/assets/SortyxLogo.jpg`, but the matching JPG is imported from `src/assets` by the header, not present at the requested `public/assets` path. The ad video path does match the public tree.
- **Impact:** Screensaver logo is expected to 404 in Vite-served/build output unless separately supplied.
- **Recommendation/benefit/risk:** Use the imported asset or put the file at the expected public path; ensure one canonical asset. Validate both dev and built URLs.
- **Certainty:** Asset/source mismatch confirmed by the frontend inventory.

### F-21 â€” No automated CI or Python dependency lock was found

- **Severity/category:** Low, reproducibility/quality process.
- **File, function, line:** No CI workflow or Python lock manifest was found in the repository inventory; [pytest.ini](../backend/pytest.ini#L1) contains test-runner options only.
- **Evidence/root cause:** Python installs use minimum-version requirements; frontend has an npm lockfile, but the backend has no corresponding fully pinned lockfile/resolved environment artifact. No workflow evidence establishes that backend tests/frontend builds run automatically.
- **Impact:** Fresh installs may resolve different Python dependency graphs, and regressions may not be caught until manual testing.
- **Recommendation/benefit/risk:** Establish target-specific Python resolutions and automate backend tests/frontend build after compatibility is demonstrated on Pi. Locking/CI adds maintenance but improves repeatability.
- **Validation:** Recreate clean environments from declared manifests; verify all required tests/builds run in CI and document exact tested Pi/Python versions.
- **Certainty:** Manifest/workflow inventory finding; absence does not itself prove a defect.

## Report 4 â€” Raspberry Pi 5 bottleneck ranking

This ranking is based on static likelihood and potential impact, **not measured performance**.

1. **Event-loop blockage during synchronous hardware/network calls (F-03).** Potentially broad impact because unrelated API and WebSocket work shares the loop. Highest priority to measure with sensor timeout, slow Supabase and I2C-failure scenarios.
2. **Camera/image pipeline CPU and memory cost.** Capture, frame processing and JPEG streaming compete with application work on the Pi. Existing latest-frame, downscale, rate-limit and offload patterns reduce risk; actual resolution/FPS/CPU and frame age are unknown. Measure before optimizing.
3. **External classification/network latency.** Cloud Run request timeouts and quota handling exist, but classification response time depends on network/service latency. This affects transaction delay, not necessarily Pi CPU.
4. **Backpressure from slow WebSocket clients (F-07).** Could stall state transitions when a client/network is slow; measure transition time with one deliberately slow client.
5. **Kiosk media decode/render costs (F-11) and polling/rerenders (F-13).** Plausible but lower-confidence and likely secondary; profile Chromium on Pi with idle video visible/hidden and dashboard polling.
6. **Supabase latency/outage behavior (F-04).** More directly a reliability/completion concern; measure request latency and recovery, especially on unstable Wi-Fi.

No evidence supports a confirmed CPU saturation, memory leak, GPU bottleneck, thermal throttle, storage bottleneck, or specific FPS target. These remain unmeasured.

## Report 5 â€” Security and reliability summary

The highest-priority safety/integrity issues are F-01/F-15 (unauthenticated sensitive interfaces combined with all-interface binds), F-14 (automatic switch from simulation to physical mode), F-02 (unverified deposit recorded as successful), F-05 (concurrent servo commands), and F-06 (false hardware-ready status). These should be reviewed before enabling physical operation or network access.

Positive evidence: startup checks GPIO pin conflicts; servo logic has smooth movement/auto-close and shutdown/emergency close paths; classification applies confidence/category/manual-review rules; camera frames are held in memory; Supabase uses client-generated IDs/upserts for some queued events; weight readings remain unavailable when uncalibrated/simulated. These controls do not negate the findings above and were not hardware-verified.

No secrets were copied into this report. Configuration values and ignored local YAML files do not establish which settings are deployed.

## Report 6 â€” Remediation and measurement roadmap

### Priority 0 â€” before physical/network operation

1. Resolve authorization and network boundaries for control, camera and WebSocket endpoints (F-01/F-15); test from an untrusted LAN client.
2. Require deliberate operator confirmation before disabling simulation and verify hardware configuration/wiring (F-14/F-16).
3. Correct the deposit-confirmation semantics and its currently test-locked expectation (F-02); do not remove sensor verification.
4. Serialize servo open/close/emergency operations; test concurrent and emergency scenarios (F-05).
5. Make health/readiness reflect actual hardware connectivity (F-06).

### Priority 1 â€” reliability and latency

1. Measure event-loop lag and move only proven blocking calls to bounded workers/async clients while retaining GPIO/I2C serialization (F-03).
2. Design a bounded durable offline outbox with reconnect and retry semantics (F-04).
3. Bound WebSocket client count, send time and per-client backlog (F-07).
4. Fix camera retry/unmount lifecycle and partial telemetry merge semantics (F-08 to F-10).

### Priority 2 â€” Pi validation and reproducibility

1. Reconcile documentation, setup scripts, OS packages, AI-provider configuration and kiosk session assumptions (F-16 to F-19).
2. Perform a clean installation on the exact Pi 5 image/Python architecture. Record resolved package versions and import/test results; specifically verify MediaPipe and GPIO/I2C dependencies.
3. Build the frontend for the intended deployment and verify static asset URLs, API/WebSocket routing, and whether the kiosk should use Vite dev or preview/production serving.
4. Profile frontend rendering behavior and video effects before changing them (F-11/F-13).

### Measurement protocol on target hardware

- **Test conditions:** Record Pi model/RAM, OS image/release, kernel, Python/Node/browser versions, camera model/resolution, power supply, ambient temperature and network type. Repeat cold and warm runs.
- **CPU/RAM/processes:** Capture per-process CPU/RSS and system memory during idle, preview-only, hand tracking, classification and sorting; use `pidstat`/`ps` or equivalent. Record duration and repeat.
- **Thermal/throttling:** Sample `vcgencmd measure_temp` and `vcgencmd get_throttled` before, during and after a sustained run; correlate with FPS/latency.
- **Camera:** Timestamp capture, backend processing/encode and browser render; calculate FPS, dropped frames and frame age percentiles. Test disconnected/reconnecting camera behavior.
- **AI/network:** Record classification request duration, response size/status, timeout/retry/quota counts, and local preprocessing/inference timings separately.
- **Backend:** Measure event-loop lag plus endpoint and WebSocket p50/p95/p99 during normal load and injected blocking sensor/DB/I2C delays.
- **Hardware:** Measure sensor read/poll duration, servo command-to-motion and close/verification time, I2C retries, and outcomes for missing/disconnected hardware. Preserve all deposit safety checks.
- **Frontend:** Use browser performance traces/profiling tools on the actual kiosk Chromium; measure long tasks, media fetch/decode, rendering work, memory, reconnect rate, and displayed FPS.
- **Database/network:** Record Supabase operation timing, failures and queue depth; test Wi-Fi loss/recovery and process restart with queued events.
- **Decision rule:** Establish a baseline, change one item at a time, repeat under identical conditions, and keep only changes that improve measured user-facing latency/FPS without weakening transaction/hardware safety.

## Audit completion and limitations

All requested repository areas were inspected through the assigned read-only passes. The report is complete as a **static audit**, not as a Raspberry Pi 5 performance certification. Live hardware/browser measurements, clean Pi dependency installation, deployed firewall/authentication, service reachability, actual OS/Python versions, and camera/servo/sensor behavior remain to be verified on the target device.

