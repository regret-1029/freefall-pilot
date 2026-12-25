# Changelog

All notable changes to **Freefall Pilot** are documented in this file.

## [0.5.1] - 2026-12-25 (Self-Audit Hardening: 9 P0/P1/P2 Fixes & Web PWA Orca Parity)

- **Backend & Screen WS Hardening**:
  - `POST /api/v1/tasks` now resolves server-confirmed `session_selection` (and returns clear HTTP 409 on zero-AI hosts) when `agent` is omitted.
  - Eliminated torn `quality_gen` header race in `WS /api/v1/screen/ws` (snapshots `(quality_gen, tier)` before off-thread encode and discards stale frames) and forces a fresh full-res capture when upgrading tiers without matching raw frame.
  - Wired `DesktopIslandController` to real `stop.result` (confirmed & partial) and `control.resumed` EventBus events.
- **Android Hardening**:
  - `PilotViewModel.submitInput()` now runs deterministic `resolveVoiceIntent` on reviewed voice drafts (`voiceAutoSend=false`) and typed commands so one-shot delegations (`让豆包…`), model requests (`用模型 X…`), switches, and stop commands work consistently without losing target metadata.
  - Reloads per-host `selectedAgent` & `streamQuality` immediately upon pairing a new PC; unlocks keyboard typing while waiting for agent switch confirmation (keeping Send blocked); makes Orca role chips horizontally scrollable with full tool list + auto-reset; adds explicit `127.0.0.1:8790` loopback guidance in pairing.
- **Web PWA Parity**:
  - `pilot/web/app.js` dynamically renders truthful Orca tool states/models in `<select>`, confirms switches via `POST /api/v1/session/select-agent`, blocks Send when selected tool is unavailable, and routes typed commands through `/api/v1/voice/resolve`.
- **Gemini Desktop Integration (`gemini`)**:
  - Added built-in Windows Google Gemini Desktop (`%LOCALAPPDATA%\Google\Gemini\Gemini.exe`, process `gemini.exe`) to WakeManager, Orca AI Tool Center (`analysis`/`writing`/`general` role candidates + voice aliases `Gemini`/`谷歌`), safe foreground-verified GUI relay, Android badge/notification naming, and Web UI.

## [0.5.0] - 2026-12-25 (Personal AI Control Center: P0 Streaming & Zero-Misroute Voice + Orca AI Tool Center + Independent Desktop Island)

- **P0 Adaptive Streaming & Strict Backpressure (`pilot/win32_screen.py`, `pilot/brain/viewport.py`, `pilot/api/routes_remote.py`, `PilotViewModel.kt`, `RemoteDisplay.kt`)**:
  - Replaced fullscreen forced 4K override with layout-only fullscreen; manual quality selection is preserved across fullscreen and switches in-band (`q:<tier>:<gen>`) over `?proto=2` (`FFP2` binary header) without reconnecting the WebSocket.
  - Default `auto` quality adapts between smooth 1280px (LAN) / 1024px (remote) while interacting and auto-delivers a crisp 1920px 4:4:4 settle frame after >=350ms idle; per-viewer quality isolation ensures a second client never overwrites the first client's tier while sharing a single OS screen grab (`RawScreenCapture`).
  - Fixed `wakeup.clear()` lost-wakeup race in `_frame_loop()`, enforced strict 1-frame-in-flight ACK stall backoff (no runaway sends on timeout), paused remote clicks on reconnect until first fresh frame arrives, and surfaced `"画面已停留 X 秒"` freeze warning when stalled >= 2s.
- **P0 Zero-Misroute Voice & Server-Confirmed Switching (`pilot/orca/voice_router.py`, `VoiceRecorder.kt`, `VoiceAndScreenLogic.kt`, `PilotViewModel.kt`)**:
  - Moved `VoiceRecorder.stopAndBuildWavAsync()` completely off the UI thread (`Dispatchers.IO`).
  - Added upfront `asr_capabilities` in `/api/v1/status` so phones route directly to system speech recognition when the PC lacks offline ASR instead of forcing the user to speak twice.
  - Froze an immutable `VoiceRecordingSnapshot` at mic press; any agent switch, reply-target change, host switch, or E-Stop during transcription diverts late transcripts safely into the draft box (zero misroute).
  - Added server-confirmed `POST /api/v1/session/select-agent` with monotonic `selection_version` and strict sentence-anchored conservative voice intent routing (switch without task creation, one-shot delegation without changing default, model request check, PC command, stop/takeover, and quoted-text false-trigger guard).
- **P1 Orca Unified AI Tool Center & Honest Model Provenance (`pilot/orca/registry.py`, `pilot/api/routes_orca.py`, `pilot/agents/codex.py`, `pilot/agents/gui_relay.py`)**:
  - Removed hardcoded `available=True` on Antigravity; separated tool installation, setup/auth, launch-only, window-relay, native reply, model-selection, and stop-confirm capabilities.
  - Separated `runtime_reported` vs `configured_unconfirmed` vs `app_managed_unknown` model provenance (capturing Codex JSONL runtime model IDs and blocking HTTP 409 when a user requests an explicit model on an unsupported window-relay tool).
  - Added per-host Orca role allocation (`coding`, `analysis`, `writing`, `office`, `desktop`, `general`), custom launch-only tool registration, desktop input lock serialization, and optional same-workdir coding serialization.
- **P1/P2 Privacy-Safe Monotonic Telemetry & Independent Desktop Status Island (`pilot/telemetry.py`, `pilot/island.py`, `pilot/tray.py`)**:
  - Added `GET /api/v1/diagnostics` + `POST /api/v1/diagnostics/client` for P50/P95 timing histograms with zero PII/prompt/path storage.
  - Added standalone non-focus-stealing Windows Desktop Status Island (`WS_EX_NOACTIVATE`, `WDA_EXCLUDEFROMCAPTURE` with auto-fallback to tray) with optional passive Lume layout follow (works with zero Lume dependency).

## [0.4.13] - 2026-12-21 (Stable Shared APK Signing for Cloud Releases)

- **Fix: cloud APK could not upgrade existing installs.** The `v0.4.12` GitHub Actions build was signed with a random per-runner debug key, so Android would reject it as a conflicting package on every phone that installed a locally-built APK. `android/app/build.gradle.kts` now honours `FFP_KEYSTORE_FILE` (+ optional password/alias env vars), `release.yml` restores the shared keystore from the `FFP_KEYSTORE_B64` secret, and the release job now **fails closed** if the secret is missing or the signer SHA-256 does not match the existing installs.

## [0.4.12] — 2026-12-21 (GitHub Releases Cloud OTA for PC & Android with China Mirrors)

- **GitHub Releases Manifest (`latest.json`)**: Updated `.github/workflows/release.yml` and `scripts/build_portable_zip.ps1` to publish `latest.json` with exact SHA-256 digests for both `freefall-pilot.apk` and `FreefallPilot-v*-win64.zip` on `regret-1029/freefall-pilot`.
- **PC Cloud Auto-Updater (`pilot/updater.py`, Tray & `/pair`)**: Checks `latest.json` across direct GitHub + China mirror prefixes (`gh-proxy.com`, `ghfast.top`, `mirror.ghproxy.com`) with mandatory SHA-256 verification; automatically caches newer cloud APKs in `<data_dir>/updates/` and broadcasts `apk.updated` over SSE to paired phones; supports one-click verified portable EXE self-update from `/pair` and Windows tray.
- **Android Independent Cloud OTA (`PilotApi.kt`, `PilotViewModel.kt`)**: Checks both local PC and `regret-1029/freefall-pilot` GitHub Releases (with China mirror failover + mandatory SHA-256 enforcement) so every friend's phone receives updates automatically when new tags are released.

## [0.4.11] — 2026-12-21 (Sub-0.5s 5G Zero-Bufferbloat WS Stream & 20x Faster Voice Control)

- **Zero-Bufferbloat Binary Screen Stream (`WS /api/v1/screen/ws` + `turbo` 5G preset)**:
  - Replaced blind TCP MJPEG streaming on Android with 1-frame-in-flight WebSocket binary JPEG frames + instant 1-byte `"a"` client ACK flow control, eliminating multi-second TCP send-buffer frame drift on 5G/relay links.
  - Added `turbo` (`极速5G`, `1024×640`, `q=56`, ~50 KB/frame) and automatically engage it on remote 5G links (restoring 1:1 `native` back on LAN Wi-Fi).
- **20× Faster Voice Computer Control (`~8-10s` → `<0.4s`)**:
  - Eliminated double 3.74s dead-port `127.0.0.1:8787` waits via fast offline-state caching (`0ms` skip) and `0.25s` connect timeout in `pilot/launcher_bridge.py`.
  - Pre-warmed 4-thread SenseVoice ONNX in background on server startup (`0ms` cold start on first command).
  - Added single-round-trip `POST /api/v1/transcribe?execute=1` (upload + transcribe + execute in one request) + instant `AudioRecord.stop()` and leading/trailing silence trimming in `VoiceRecorder.kt`.

## [0.4.10] — 2026-12-21 (5G Failover Input WS Reconnect, Browser Voice Launch & UIPI Diagnostics)

- **Instant Input WS & MJPEG Reconnect on Failover (`PilotViewModel.kt`)**: Tracks active `inputWsBaseUrl` & `mjpegBaseUrl` and immediately tears down and reopens the real-time Trackpad/WASD WebSocket and MJPEG stream whenever `store.baseUrl` switches between LAN Wi-Fi and 5G Mesh VPN (`Oray/Tailscale`).
- **Fixed Voice/Quick "打开浏览器 / Edge / Chrome" Crash (`pilot/desktop_actions.py`)**: Replaced `subprocess.Popen(["msedge.exe"])` (which threw `WinError 2` since browsers live in Windows `App Paths`, not `%PATH%`) with `os.startfile()` + default-browser fallback + safe `OSError` handling.
- **Point-Level Windows UIPI Elevation Detection (`pilot/win32_screen.py`, `pilot/api/routes_remote.py`)**: Detects when the user clicks or types into an elevated Administrator window (such as 贝锐蒲公英 UI or Task Manager) while Pilot is non-elevated, returning a clear Chinese explanation instead of silently swallowing input.

## [0.4.9] — 2026-12-21 (Mesh VPN Remote Access, Auto Dual-URL Sync & Friendly Diagnostics)

- **Smart Network Classification (`pilot/tunnel.py`)**: Separates real physical LAN adapters (with default gateway) from mesh VPN adapters (**Tailscale / 蒲公英 Oray / EasyTier / ZeroTier / WireGuard**), filters out proxy TUN (`Clash`/`cfw`/`198.18.0.0/15`) and VirtualBox host-only (`192.168.56.*`) adapters, and outputs directly reachable `http://<vpn_ip>:8790` endpoints instead of broken port-443 `https://*.ts.net`.
- **Automatic Dual-URL Sync & Adaptive 5G Quality**: `/api/v1/pair` and `/api/v1/status` advertise `network.lan_url` + `network.remote_url`; Android auto-saves both for zero-config Wi-Fi ↔ 5G failover, allows `http://` for private/CGNAT mesh IPs in Settings, and auto-steps down from `native` to `1080p` when failing over to remote cellular mesh links (auto-restoring `native` back on LAN).
- **Actionable Chinese Network Diagnostics**: Detects cellular CGNAT (`100.64.0.0/10`) → private LAN mismatches, firewall port-8790 timeouts, and proxy TUN/AP isolation with clear Chinese guidance.

## [0.4.8] — 2026-12-21 (1:1 Native / True 4K Zero-Scale 4:4:4 Stream)

- Replaced downscaled `1440p`/`1920p` default capture with **`native` (1:1 zero-downscale up to true 4K `3840px`, JPEG `q=94`, `4:4:4` full chroma)**: faster than CPU downscaling (~55ms / ~17 FPS on `2560×1600`, zero ClearType pixel blur, and automatic true `3840×2160` 4K output on 4K displays).
- Upgraded Android Compose renderer to `FilterQuality.High`, extended pinch-to-zoom to `6x`, and displayed the actual live frame resolution (`4K原画` / `原画1600p` / `1080p` / `流畅`) in both portrait and landscape HUDs.

## [0.4.7] — 2026-12-21 (In-App OTA Push Self-Update)

- **Backend APK Auto-Broadcast**: Cached APK metadata (`mtime + size`) exposed in `/api/v1/status` (`apk` object), automatic `apk.updated` SSE broadcast whenever a newer APK is written to `dist/freefall-pilot.apk`, plus loopback-only `POST /api/v1/apk/notify` for instant push triggers.
- **Android One-Tap OTA Self-Update**:
  - `PilotForegroundService` listens for `apk.updated` SSE events and posts a high-priority update notification when `version_code > BuildConfig.VERSION_CODE`.
  - In-app top `OtaUpdateBanner` + Settings "检查应用更新 / 立即更新" downloads `/app.apk` with live progress, verifies exact **SHA-256**, guides API 26+ `REQUEST_INSTALL_PACKAGES` permission once, and opens the native Android package installer via `FileProvider` (preserving pairing state).

## [0.4.6] — 2026-12-21 (Crisp 4:4:4 HD/Ultra Stream, Everywhere Voice Control & Landscape Fullscreen)

### Video Quality & True Immersive Landscape Fullscreen
- Replaced blurry `StretchBlt(COLORONCOLOR)` + `960px q=55 4:2:0` + `RGB_565` + `FilterQuality.Low` capture/render pipeline with persistent thread-local `mss` capture, `BOX` area-averaging downscale, and `4:4:4` (`subsampling=0`) JPEG encoding across three presets:
  - `smooth` (`1152px`, q=68, 4:2:0)
  - `hd` (default, `1440px`, q=78, 4:4:4 crisp desktop text)
  - `ultra` (auto-enabled in fullscreen, `1920px`, q=84, 4:4:4)
- Upgraded Android MJPEG decoder to `Bitmap.Config.ARGB_8888` and Compose rendering to `FilterQuality.Medium`.
- Implemented true auto-landscape immersive fullscreen (`SCREEN_ORIENTATION_SENSOR_LANDSCAPE`, `WindowInsetsControllerCompat` system-bar hiding, short-edge cutout fill, `configChanges` to keep MJPEG/WS alive on rotation, collapsible HUD with `铺满/完整`, `超清/高清/流畅`, `点按`, floating `WASD` overlay, floating voice button, and one-tap E-Stop).

### Voice Computer Control Everywhere
- Restored the direct voice-to-PC mode in the Android UI:
  - Bottom dock `发给AI | 控电脑` two-way toggle;
  - Prominent hold-to-talk **语音控电脑** button + quick command chips at the top of the `遥控` panel;
  - Compact **语音控** hold button on the `触控板 / WASD` action bar and inside the landscape fullscreen HUD.
- Added built-in Windows native voice command execution (`execute_builtin_voice_command()`, `StopGate`-fenced) covering volume/media keys, scrolling, mouse clicks, common shortcuts, text typing, instant website/app launch, and `allow_high_risk` lockscreen — works out of the box without installing `voice-ai-launcher`.
- Added automatic Android native `RecognizerIntent` speech-to-text fallback whenever the PC has no local SenseVoice ASR model installed.

## [0.4.5] — 2026-12-21 (Sub-0.5s Real-Time Control, WASD Pad & Portable Win64 Bundle)

- Upgraded MJPEG streaming to `asyncio.Event` push wakeup, added `WS /api/v1/input/ws` with `StopGate` fencing + `release_all` on disconnect, 1:1 physical `move_rel`, `TrackpadMath.kt` sub-pixel accumulator & acceleration, and a 3-mode `WASD` controller (`鼠标` / `WASD键` / `方向键`).
- Added zero-Python Windows system-tray portable packaging (`pilot/tray.py`, `scripts/build_portable_zip.ps1`, `.github/workflows/release.yml`, and `/pair` workdir picker).

## [0.4.4] — 2026-12-21 (Open-Source Readiness & Modularization)

### Architecture & Maintainability
- Decomposed four large backend modules into focused, contributor-friendly subpackages while keeping 100% backward-compatible imports:
  - `pilot/agents/` (`router.py`, `discovery.py`, `codex.py`, `antigravity.py`, `gui_relay.py`)
  - `pilot/brain/` (`supervisor.py`, `viewport.py`, `events.py`, `control.py`, `event_bus.py`)
  - `pilot/api/` (`schemas.py`, `state.py`, `routes_admin.py`, `routes_tasks.py`, `routes_remote.py`)
  - `pilot/win32_screen.py`, `pilot/win32_injector.py`, `pilot/wire_commands.py`, `pilot/command_executor.py`
- Added Gradle Wrapper (`8.11.1`) and removed machine-specific JDK paths from `android/gradle.properties`.

### Testing & CI
- Added fast JVM Android unit tests (`PilotApiTest.kt` with `MockWebServer`): QR parser, pairing, dual-URL failover on network outage, honest HTTP `503` partial E-Stop receipts, lock-screen E-Stop failover, `409` confirmation handling, default-off screenshot payloads, and `stale_unknown` acknowledgement.
- Added `.github/workflows/ci.yml` running Python isolated tests, wheel build/clean-venv smoke test, Web syntax check, and Android JVM unit tests + debug APK build.

### Open-Source Polish
- Added MIT `LICENSE`, `SECURITY.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, bilingual GitHub `README.md` (English) + `README_ZH.md` (Chinese), and `docs/media/README.md` demo guide.
- Upgraded `scripts/start_pilot.ps1` with `-Check` (environment doctor), `-Setup` (interactive workdir/PIN wizard), `-NoBrain`, and clean wheel/venv auto-detection.
- Scrubbed remaining local paths and test fixtures for public repository hygiene.

## [0.4.3] — 2026-12-21

- **Stale Task Acknowledgement Loop**: Added `POST /api/v1/tasks/{id}/acknowledge` plus Web & Android "Inspected on PC" controls to resolve `stale_unknown` tasks cleanly.
- **Android Dual-URL Failover**: Added LAN ↔ Remote HTTPS automatic failover during SSE reconnects and lock-screen/notification E-Stop.
- **Safe Staged-Frame Dedup**: Check idempotent `request_id` and E-Stop gates *before* consuming a staged preview frame so network retries never burn the preview.
- **Atomic Freefall Confirm Claim**: Enforced single-winner claim + generation check before sending `confirm.reply` over WebSocket.
- **Spawn & Pause Sync**: Synchronously await and reap mid-spawn subprocesses on E-Stop; immediately publish `viewport.updated` SSE when a scoped window pauses.
- Integrated modular Jetpack Compose Android UI (`Horizon`, `RemoteDisplay`, `ControlDeck`, `ActivitySpace`, `MessageDock`, `PilotSheets`, `Pairing`, `Theme`).

## [0.4.2] — 2026-12-20

- Unified `StopGate` generation fencing across every executor and agent entry point (including per-character typing, in-place drag release, and Antigravity instant-desktop launch).
- Fixed honest E-Stop HTTP `503` status on `partial` stops and verified Brain process exit via `poll()`.
- Added `viewport_version` frame barrier to prevent late full-screen captures from overwriting window-scoped frames.
- Added per-`request_id` async lock serialization and protected terminal/preview states from background reconciliation overwrite.

## [0.4.1] — 2026-12-20

- Hardened E-Stop races (copy-then-stop, paste-then-stop, upload-then-stop), honest GUI relay outcomes (`copied` / `sent_unconfirmed`), default-off screenshots with explicit preview staging, empty default `agent_workdir`, and clean wheel + APK provenance delivery.

## [0.4.0] — 2026-12-20

- Initial Sharkode-inspired mobile cockpit: multi-agent routing (Codex, Antigravity, DeepSeek, WorkBuddy, Doubao, Freefall), window-scoped MJPEG streaming with live cursor, virtual trackpad, phone IME paste, CF_HDROP file upload, and Android native app.
