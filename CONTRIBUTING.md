# Contributing to Freefall Pilot

Contributions, bug reports, security audits, and new agent adapters are welcome!

## Repository Architecture

```text
freefall-pilot/
├── pilot/
│   ├── stop_gate.py          # Single authoritative StopGate + monotonic generation fencing
│   ├── ledger.py             # SQLite ledger (tasks, invites, devices, atomic confirms, audit log)
│   ├── security.py           # Command risk classifier, PBKDF2 PIN hashing, IP rate limiter
│   ├── config.py             # Portable config + Windows DPAPI secret storage
│   ├── agents/               # Pluggable multi-agent router & adapters
│   │   ├── router.py         #   AgentRouter + global authoritative emergency_stop_all()
│   │   ├── discovery.py      #   Binary discovery (codex, agy) & OS process-tree termination
│   │   ├── codex.py          #   GPT / Codex CLI streaming JSONL + sandbox isolation
│   │   ├── antigravity.py    #   Antigravity ConversationService / agy CLI / GUI fallback
│   │   └── gui_relay.py      #   Foreground-verified safe window relay (DeepSeek/WorkBuddy/Doubao)
│   ├── brain/                # Freefall Owner WebSocket supervisor
│   │   ├── supervisor.py     #   Subprocess lifecycle & HMAC owner handshake
│   │   ├── viewport.py       #   Viewport scoping, versioned frame barrier, adaptive FPS
│   │   ├── events.py         #   Inbound WebSocket events + atomic Freefall confirm claims
│   │   ├── control.py        #   Loopback TCP control RPC, reconciliation, mode switch, E-Stop
│   │   └── event_bus.py      #   In-memory SSE ring buffer (Last-Event-ID replay)
│   ├── api/                  # Modular FastAPI HTTP/SSE/MJPEG control plane
│   │   ├── schemas.py        #   Pydantic request contracts
│   │   ├── state.py          #   PilotAppState, staged preview frames, AuthContext
│   │   ├── routes_admin.py   #   Pages, /pair, QR, invites, PIN, tunnel, APK, devices, audit
│   │   ├── routes_tasks.py   #   Status, agents, tasks, E-Stop/resume, confirms, modes, commands
│   │   └── routes_remote.py  #   Windows, viewport, upload, touch/IME input, ASR, screen, SSE
│   ├── win32_screen.py       # DPI-aware screen/window capture, window enumeration, CF_HDROP
│   ├── win32_injector.py     # Low-level Win32 SendInput ctypes bindings, KillSwitch, WinInputInjector
│   ├── wire_commands.py      # Canonical Freefall wire command parser
│   ├── command_executor.py   # Generation-fenced wire command executor
│   └── web/                  # Zero-install PWA fallback cockpit
├── android/                  # Native Jetpack Compose Android client + foreground service
│   └── app/src/
│       ├── main/java/com/freefall/pilot/
│       │   ├── data/         #   Models + Keystore-encrypted PilotStore
│       │   ├── net/          #   OkHttp PilotApi (dual-URL failover, MJPEG, SSE, E-Stop)
│       │   ├── service/      #   Foreground SSE notification service & lock-screen E-Stop
│       │   └── ui/           #   Modular Compose cockpit (Horizon, RemoteDisplay, ControlDeck, etc.)
│       └── test/             #   Fast JVM unit tests (MockWebServer, zero emulator needed)
├── scripts/                  # PowerShell launch & user-logon autostart scripts
└── tests/                    # Pytest suites (race conditions, E-Stop fencing, permissions, packaging)
```

## Development Setup

### Python Backend (Windows 10/11, Python 3.11+)

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev]"

# Run isolated test suite (safe, deterministic, does not touch your desktop)
python -B -m pytest -q -p no:cacheprovider -k "not real_windows and not real_freefall and not live_codex"

# Syntax check the Web PWA client
node --check pilot/web/app.js
```

### Android Client (JDK 17 + Android SDK 36)

```bash
cd android
./gradlew testDebugUnitTest --no-daemon
./gradlew assembleDebug --no-daemon
```

## Core Safety Invariants for PRs

Before opening a pull request that touches execution, agents, or permissions, verify these invariants hold:

1. **Every mutating action is generation-fenced**: Capture `gen = self.stop_gate.snapshot()` before async/blocking work and verify `self.stop_gate.is_valid(gen)` (or execute inside `stop_gate.run_if_valid(gen, ...)`) right before committing any OS/subprocess/network side effect.
2. **Never fabricate stop confirmation**: If an adapter cannot prove a remote/external task stopped, mark it `stale_unknown` and keep E-Stop `stop_status = "partial"` (HTTP `503`).
3. **Never silently attach screenshots**: Screenshots must remain opt-in per message using an explicit previewed frame token.
4. **Add a regression test first**: Reproduce any bug or race condition as a deterministic test under `tests/` (or `android/app/src/test/`) before fixing it.

## Adding a New Agent Adapter

1. Add a focused adapter mixin under `pilot/agents/<your_agent>.py`.
2. Wire discovery into `AgentRouter.list_agents()` and dispatch into `AgentRouter._submit_unlocked()` in `pilot/agents/router.py`.
3. Handle termination cleanly in `AgentRouter.emergency_stop_all()` (kill process tree + wait, or mark `stale_unknown` honestly if uncancellable).
4. Add isolated tests covering submit, idempotent `request_id` retry, and mid-flight E-Stop.
