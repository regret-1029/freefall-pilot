# Changelog

All notable changes to **Freefall Pilot** are documented in this file.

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
