# Security Policy

## Threat Model & Safety Architecture

**Freefall Pilot** bridges a paired mobile device to a logged-in interactive Windows desktop and local AI coding/desktop agents. Because desktop input injection and AI code execution are high-impact capabilities, safety is enforced in code rather than left to prompts:

1. **Generation-Fenced Emergency Stop (`pilot/stop_gate.py`)**
   - Every E-Stop (`trip()`) and every explicit unlock (`resume()`) increments a monotonic `generation` counter.
   - Every mutating execution path (per-character keyboard typing, mouse drag steps, window clipboard/paste/enter, instant desktop launches, Codex/Antigravity subprocess spawns, and Freefall high-risk approvals) snapshots and re-verifies `generation` before committing any side effect.
   - Unlocking control (`POST /api/v1/resume`) requires a full paired device token (never the low-privilege `X-Stop-Token`) and always resumes in low-privilege `dry-run` / `workspace-write` mode.

2. **Honest Stop Receipts (No Silent False Positives)**
   - `POST /api/v1/stop` returns HTTP `200` (`stop_status: "confirmed"`) **only** when local input is blocked AND every active managed/external agent is confirmed stopped.
   - If an external agent lacks a remote cancel API or fails to confirm exit, the server returns HTTP `503` (`stop_status: "partial"`) and marks those tasks `stale_unknown` until the user inspects the PC and explicitly acknowledges them (`POST /api/v1/tasks/{id}/acknowledge`).

3. **Explicit Privilege Boundaries & Public Tunnel Downgrade**
   - **Secrets at rest**: Internal/stop tokens are encrypted with Windows DPAPI on PC (`pilot/config.py`) and Android Keystore AES-256-GCM on mobile (`PilotStore.kt`).
   - **Pairing**: `/pair`, `/api/v1/qr.png`, `/api/v1/pin`, and `/api/v1/tunnel` are strictly loopback-only (`127.0.0.1` / `::1`, rejecting `X-Forwarded-For` / `CF-Connecting-IP`). Invites are 5-minute single-use codes.
   - **Step-up confirmation**: Switching Freefall to `drive`, Codex to `danger-full-access`, or running high-risk system commands returns HTTP `409` and requires explicit confirmation + optional PBKDF2 PIN.
   - **Public Quick Tunnel downgrade**: Requests arriving via Cloudflare Quick Tunnel automatically block direct mouse/keyboard injection (`/api/v1/input`), `drive` mode, `danger-full-access`, and high-risk system commands.
   - **Privacy-first screenshots**: New tasks, replies, and voice instructions default to **no screenshot**. Attaching a frame requires staging an explicit preview bound to `(actor, viewport_version, frame_seq)`.

## Known Non-Goals / Boundaries

- **Interactive desktop requirement**: Screen capture and input injection require an unlocked interactive Windows session. Never install as a Windows Service (Session 0).
- **External GUI apps**: Window-relay targets (DeepSeek, WorkBuddy, Doubao) verify foreground window/process before pasting, but cannot retract an `Enter` keystroke once delivered.
- **APK signing**: Debug builds shipped during beta testing are explicitly labeled `debug` with SHA-256 checksums. Build and sign your own release APK with a private keystore before distributing externally.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities (authentication bypass, command blacklist bypass, E-Stop race conditions, token leakage, etc.). Instead, use GitHub **Private Vulnerability Reporting** (Security Advisories) or contact the repository maintainers directly with reproduction steps.
