# Freefall Pilot (掌舵)

**Mobile mission-control cockpit for Windows AI coding agents & live desktop supervision — built with hardware-grade Emergency Stop engineering.**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)
[![Platform: Windows 10/11](https://img.shields.io/badge/Host-Windows%2010%2F11-0078D6.svg)](#quick-start)
[![Client: Android + PWA](https://img.shields.io/badge/Client-Android%20Compose%20%2B%20PWA-3DDC84.svg)](#android-app--pwa-cockpit)

[English](README.md) | [简体中文](README_ZH.md)

---

## Why Freefall Pilot?

Leaving your desk while AI agents edit code, run shell commands, or click through your Windows desktop usually leaves you stuck between two bad choices: remote-desktop apps that know nothing about agent tasks/approvals, or terminal wrappers that go blind the moment an agent touches a GUI app.

**Freefall Pilot** bridges both worlds into a single one-handed mobile cockpit (Native Jetpack Compose Android app + zero-install Web PWA) governed by an **authoritative Emergency Stop & safety ledger**:

| Capability | Traditional Remote Desktop *(RustDesk / ToDesk / Moonlight)* | CLI-Only Agent Remotes *(SSH / mobile terminal wrappers)* | **Freefall Pilot** |
|---|:---:|:---:|:---:|
| Multi-agent orchestration *(Codex CLI, Antigravity, Freefall, GUI desktop AIs)* | — | Single CLI | **Unified router + SQLite ledger** |
| Window-scoped live screen + virtual cursor + touch/trackpad + IME paste | Full desktop only | — | **Window-scoped barrier + direct input** |
| Step-up approval gates *(Freefall clicks, `drive` mode, `danger-full-access`, high-risk shell)* | — | Partial | **HTTP 409 + PBKDF2 PIN + atomic claim** |
| **Hardware-style E-Stop** *(monotonic generation fencing + honest `503` partial receipts)* | Disconnect only | `Ctrl+C` only | **<10ms local block + process tree kill + lock-screen Stop** |
| Privacy-first screenshots *(opt-in preview bound to viewport version)* | Always streaming | N/A | **Off by default; per-message preview** |
| LAN ↔ Remote HTTPS dual-URL auto-failover (including lock-screen E-Stop) | Relay dependent | Manual reconnect | **Built-in automatic failover** |

> **Interactive Desktop Requirement**: Windows screen capture, clipboard transfer, window focus, and `SendInput` require an **unlocked, logged-in interactive Windows desktop session**. Lock screens, UAC elevation prompts, and Session 0 (Windows Services) cannot be captured or driven. Do not install Freefall Pilot as a Windows Service.

---

## Architecture & Generation-Fenced Emergency Stop

```mermaid
flowchart LR
    subgraph Mobile["Mobile Cockpit (Android Compose / Web PWA)"]
        UI["Viewport + Trackpad + Voice + Task Ledger"]
        SVC["Foreground SSE Service & Lock-Screen E-Stop"]
    end

    subgraph PC["Windows Interactive Host (freefall-pilot)"]
        API["FastAPI Control Plane\npilot/api/ (Cookie + Token + PIN)"]
        GATE["StopGate (Monotonic Generation Fence)\npilot/stop_gate.py"]
        LEDGER["SQLite Ledger & Audit\npilot/ledger.py"]
        ROUTER["AgentRouter\npilot/agents/"]
        BRAIN["BrainSupervisor\npilot/brain/"]
        WIN["Win32 Screen & SendInput\npilot/win32_*.py"]
    end

    subgraph Backends["Local AI Agents & Desktop"]
        CODEX["GPT / Codex CLI\n(--json stream + resume)"]
        AGY["Antigravity\n(Conversation API / agy CLI)"]
        GUI["DeepSeek / WorkBuddy / Doubao\n(Foreground-Verified Relay)"]
        FF["Freefall Brain\n(HMAC Owner WS + confirm.request)"]
    end

    UI <-->|"HTTP / MJPEG / SSE\n(LAN ↔ HTTPS Failover)"| API
    SVC -->|"POST /api/v1/stop\n(X-Stop-Token)"| API
    API --> GATE
    API --> LEDGER
    API --> ROUTER
    API --> WIN
    ROUTER --> CODEX
    ROUTER --> AGY
    ROUTER --> GUI
    ROUTER --> BRAIN
    BRAIN <-->|"HMAC WS + Loopback TCP"| FF
    BRAIN --> WIN
```

### Hardware-Grade E-Stop Semantics

Most AI desktop agents treat "Stop" as a best-effort UI button. Freefall Pilot enforces four hard invariants:

1. **Monotonic Generation Fencing**: Every `trip()` *and* every explicit `resume()` increments `StopGate.generation`. Every mutating step — per-character Unicode typing, mouse drag interpolation, clipboard paste + Enter, instant desktop launch, subprocess spawn, and approval resolution — validates its captured `generation` right before committing to the OS. An old task can **never** silently resume after you unlock control.
2. **In-Place Input Release**: Tripping E-Stop immediately releases every held key and mouse button *in place* (never snapping the cursor to a drag destination) in milliseconds.
3. **Honest Receipts (Never Fabricate `confirmed`)**: `POST /api/v1/stop` returns HTTP `200` (`stop_status: "confirmed"`) **only** when local inputs are blocked AND every active managed/external agent is verified terminated. If an external agent has no remote cancel API or fails to confirm exit, the server returns HTTP `503` (`stop_status: "partial"`) and flags those tasks `stale_unknown`.
4. **Human Inspection Closure**: `stale_unknown` tasks remain explicitly flagged until you inspect your PC and click **Inspected on PC** (`POST /api/v1/tasks/{id}/acknowledge`), preventing silent drift in your task ledger.

---

## Supported Agents & Honest Capability Matrix

| Agent | Integration | Native Replies | Multi-Turn Resume | Safety / Approval Gate | E-Stop Confirmability |
|---|---|:---:|:---:|---|---|
| **GPT / Codex** | Local `codex.exe` (`exec --json` / `resume`) | Yes | Yes (`thread_id`) | Explicit `agent_workdir` required; `danger-full-access` requires `409` + PIN | Process-tree kill + exit wait (**confirmed**) |
| **Freefall** | Local `freefall-brain` HMAC Owner WebSocket | Yes | Yes (follow-up) | Defaults to `dry-run`; `drive` requires `409` + PIN; Brain `confirm.request` forwarded to phone | Local fence + WS nack + TCP stop + process kill (`partial` if unreachable) |
| **Antigravity** | `ConversationService` API / `agy.exe` CLI | Transcript / CLI | — | Fast-path desktop opens fenced by `StopGate` | CLI kill **confirmed**; remote API marked `stale_unknown` (`partial`) |
| **DeepSeek / WorkBuddy / Doubao** | Foreground-verified GUI window relay | No (`copied` / `sent_unconfirmed`) | — | Refuses paste if foreground process mismatches target app | E-Stop blocks copy→paste & paste→Enter; already-sent `Enter` cannot be retracted |

---

## Demo Media

> Real-device demo GIFs are tracked in [`docs/media/`](docs/media/README.md). Record 3 short clips (`demo-cockpit.gif`, `demo-approval.gif`, `demo-estop.gif`) using the ffmpeg preset in [`docs/media/README.md`](docs/media/README.md) to populate the showcase below.

| Mobile Cockpit & Window Viewport | Step-Up Approval & PIN | Lock-Screen E-Stop & Resume |
|---|---|---|
| *`docs/media/demo-cockpit.gif`* | *`docs/media/demo-approval.gif`* | *`docs/media/demo-estop.gif`* |

---

## Quick Start

### Prerequisites

- **Host OS**: Windows 10 / 11 (64-bit), logged-in interactive desktop session.
- **Python**: Python `3.11+`.
- **Optional Integrations** *(detected automatically; missing items warn gracefully without blocking startup)*:
  - **Codex CLI** (`codex.exe`, signed in with your ChatGPT plan) for GPT/Codex tasks.
  - **Freefall Desktop** for vision-based GUI driving & confirmation prompts.
  - **cloudflared** for one-click Cloudflare Quick Tunnel HTTPS remote access.
  - **Offline SenseVoice ASR** for local phone voice-to-text transcription.

### 1. Install

#### Option A: From a built Wheel (recommended for clean hosts)

```powershell
py -3.11 -m venv "$env:USERPROFILE\freefall-pilot-venv"
& "$env:USERPROFILE\freefall-pilot-venv\Scripts\Activate.ps1"
python -m pip install --upgrade pip
pip install .\freefall_pilot-0.4.12-py3-none-any.whl

freefall-pilot --version
freefall-pilot info
```

#### Option B: From Source (developers / contributors)

```powershell
git clone https://github.com/regret-1029/freefall-pilot.git
cd freefall-pilot

py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev]"

# Verify environment readiness
.\scripts\start_pilot.ps1 -Check
```

### 2. Configure Workdir & Safety PIN (First Run)

```powershell
# Interactive wizard (sets Codex allowed workspace + optional 4-32 char PIN)
.\scripts\start_pilot.ps1 -Setup

# Or via CLI directly:
freefall-pilot set-workdir "C:\Projects\my-workspace"
freefall-pilot set-pin
```

### 3. Launch & Pair Your Phone

```powershell
# Bind to LAN (0.0.0.0:8790) and open local QR pairing page http://127.0.0.1:8790/pair
.\scripts\start_pilot.ps1 -Lan -OpenPair

# Or without Freefall Brain (Codex / Antigravity / Window Relay / Live Screen & Touch only)
.\scripts\start_pilot.ps1 -Lan -OpenPair -NoBrain
```

1. On your Windows PC, open `http://127.0.0.1:8790/pair` *(strictly loopback-only)*.
2. **Web PWA (zero install)**: Scan the single-use 5-minute QR code with your phone browser. Session token is stored in an `HttpOnly; SameSite=Strict` cookie.
3. **Native Android App**: Build or place `dist/freefall-pilot.apk` (with SHA-256 provenance displayed on `/pair`), install it, and tap **Scan QR**.

---

## Android App & PWA Cockpit

- **Native Android App** (`android/`, Kotlin + Jetpack Compose + Material 3):
  - Modular cockpit (`Horizon`, `RemoteDisplay`, `ControlDeck`, `ActivitySpace`, `MessageDock`, `PilotSheets`, `Pairing`).
  - Hardware-backed Android Keystore (AES-256-GCM) token storage.
  - Persistent foreground SSE service with **one-tap lock-screen / notification E-Stop** using a scoped `X-Stop-Token`.
  - Automatic **LAN ↔ Remote HTTPS failover** during status probes, SSE reconnects, and emergency stops.
- **Web PWA Fallback** (`pilot/web/`): Works out-of-the-box in mobile Chrome/Edge/Safari with zero app installation.

### Building & Testing the Android APK

Requires **JDK 17** and **Android SDK (`compileSdk 36`, `minSdk 26`)**.

```bash
cd android

# Run fast JVM unit tests (MockWebServer, zero emulator required)
./gradlew testDebugUnitTest --no-daemon

# Build debug beta APK
./gradlew assembleDebug --no-daemon
```

> **Release Signing**: Never commit a `.jks` / `.keystore` or signing passwords to Git. Configure `signingConfigs.release` via local environment variables or an untracked `keystore.properties` before running `./gradlew assembleRelease`. Beta builds without a release keystore are explicitly labeled `debug` with their SHA-256 hash on `/pair`.

---

## Testing & Verification

```powershell
# 1. Python isolated regression suite (safe: mocks OS input & external logins)
python -B -m pytest -q -p no:cacheprovider -k "not real_windows and not real_freefall and not live_codex"

# 2. Web PWA syntax check
node --check pilot/web/app.js

# 3. Android JVM unit tests
cd android
.\gradlew.bat testDebugUnitTest --no-daemon
```

---

## Optional: Interactive User-Logon Autostart & Uninstall

```powershell
# Register an interactive user-logon Task Scheduler entry (NEVER a Windows Service)
.\scripts\install_autostart.ps1 -Lan

# Remove autostart task
.\scripts\uninstall_autostart.ps1

# Uninstall package (optional: remove %USERPROFILE%\.freefall-pilot to wipe ledger/config)
pip uninstall -y freefall-pilot
```

---

## Security, Contributing & License

- **Security Architecture & Reporting**: See [SECURITY.md](SECURITY.md).
- **Architecture Map & Contributor Guide**: See [CONTRIBUTING.md](CONTRIBUTING.md).
- **Release History**: See [CHANGELOG.md](CHANGELOG.md).
- **License**: Released under the [MIT License](LICENSE).
