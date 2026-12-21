# 掌舵 · Freefall Pilot (`v0.4.12`)

**面向 Windows 桌面 AI 代理与实时控屏的手机驾驶舱——把多 Agent 调度、窗口级看屏交互与硬件级急停思维做到一起。**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)
[![Platform: Windows 10/11](https://img.shields.io/badge/Host-Windows%2010%2F11-0078D6.svg)](#快速上手)
[![Client: Android + PWA](https://img.shields.io/badge/Client-Android%20Compose%20%2B%20PWA-3DDC84.svg)](#android-原生客户端与-pwa-驾驶舱)

[English](README.md) | [简体中文](README_ZH.md)

---

## 为什么做 Freefall Pilot？

当你离开工位，让电脑上的 AI 改代码、跑命令或操作桌面软件时，现有工具往往各缺一半：
- **传统远程桌面**（RustDesk / ToDesk / Moonlight）只有像素画面，不懂 AI 任务账本、多轮续聊与高风险审批；
- **纯命令行远程终端**只能看文字流，一旦涉及桌面窗口、图形软件或点按纠偏就彻底失明。

**Freefall Pilot** 将两者融合成单手可操作的手机驾驶舱（原生 Jetpack Compose Android App + 免安装 Web PWA），并把**硬件级急停思维**落进每一层代码：

| 核心能力 | 传统远程桌面 *(RustDesk / ToDesk)* | 纯 CLI 远程终端 | **Freefall Pilot** |
|---|:---:|:---:|:---:|
| 多 AI 代理统一调度 *(Codex CLI / Antigravity / Freefall / 桌面 GUI 助手)* | — | 单一 CLI | **统一路由 + SQLite 任务账本** |
| 窗口级实时看屏 + 虚拟鼠标光标 + 触控板 + 手机输入法粘贴 + 文件互传 | 仅整屏 | — | **窗口版本围栏 + 精准控屏** |
| 高风险分级审批 *(Freefall 敏感点击 / `drive` / `danger-full-access` / 高危命令)* | — | 局部支持 | **HTTP 409 + PBKDF2 PIN + 原子单次裁决** |
| **硬件级急停** *(单调代际围栏 + 诚实 `503` 部分急停回执 + 锁屏通知栏急停)* | 仅断连 | 仅 `Ctrl+C` | **毫秒级本机封锁 + 进程树终止 + 人工核查闭环** |
| 隐私最小化附图 *(默认关闭，逐条预览并绑定视口版本)* | 持续传屏 | 无 | **默认不附图；切窗/最小化立即暂停采集** |
| 局域网 ↔ 公网 HTTPS 双地址自动切换（含锁屏急停备链） | 依赖中继 | 手动重连 | **状态探测、SSE 重连与急停全自动切链** |

> **交互桌面前提**：Windows 抓屏、剪贴板、窗口置顶与 `SendInput` 键鼠注入依赖**已登录且未锁定的交互桌面会话**。锁屏界面、UAC 提权窗口及 Session 0（Windows 服务）无法抓屏或驱动。请勿将其注册为 Windows 服务。

---

## 系统架构与代际围栏急停机制

```mermaid
flowchart LR
    subgraph Mobile["手机驾驶舱（Android Compose / Web PWA）"]
        UI["实时视口 + 触控板 + 语音 + 任务账本"]
        SVC["前台 SSE 保活服务 & 锁屏一键急停"]
    end

    subgraph PC["Windows 交互桌面宿主机（freefall-pilot）"]
        API["FastAPI 控制面\npilot/api/（Cookie / Token / PIN）"]
        GATE["StopGate 单调代际围栏\npilot/stop_gate.py"]
        LEDGER["SQLite 任务与审计账本\npilot/ledger.py"]
        ROUTER["AgentRouter 多脑路由\npilot/agents/"]
        BRAIN["BrainSupervisor\npilot/brain/"]
        WIN["Win32 抓屏与键鼠引擎\npilot/win32_*.py"]
    end

    subgraph Backends["本地 AI 代理与桌面"]
        CODEX["GPT / Codex CLI\n(--json 流式 + resume)"]
        AGY["Antigravity\n(Conversation API / agy CLI)"]
        GUI["DeepSeek / WorkBuddy / 豆包\n(前台窗口核验接力)"]
        FF["Freefall Brain\n(HMAC Owner WS + confirm.request)"]
    end

    UI <-->|"HTTP / MJPEG / SSE\n(局域网 ↔ HTTPS 自动切链)"| API
    SVC -->|"POST /api/v1/stop\n(低权限 X-Stop-Token)"| API
    API --> GATE
    API --> LEDGER
    API --> ROUTER
    API --> WIN
    ROUTER --> CODEX
    ROUTER --> AGY
    ROUTER --> GUI
    ROUTER --> BRAIN
    BRAIN <-->|"HMAC WS + 本机控制信道"| FF
    BRAIN --> WIN
```

### 4 条硬性安全不变量

1. **单调代际围栏（Generation Fencing）**：每次触发急停（`trip()`）**以及**每次恢复控制（`resume()`）都会递增 `StopGate.generation`。逐字输入、拖拽插值、复制粘贴回车、桌面快捷启动、子进程拉起与审批放行在真正落盘/注入 OS 前都会再次核验代际号——**旧任务绝无可能在恢复控制后偷偷复活**。
2. **原地释放输入**：触发急停时立即原地松开所有按住的按键与鼠标键，绝不把光标甩向拖拽终点。
3. **诚实回执（绝不假报“已停止”）**：仅当本机拦截且所有关联子进程/外部执行方均确认退出时，`POST /api/v1/stop` 才返回 HTTP `200`（`stop_status: "confirmed"`）；若外部应用无撤回接口或未能确认退出，严格返回 HTTP `503`（`stop_status: "partial"`）并将对应任务标为 `stale_unknown`。
4. **人工核查闭环**：`stale_unknown` 任务会持续显式提示，直到用户在电脑核查后点击「我已在电脑核查」（`POST /api/v1/tasks/{id}/acknowledge`）才会闭环消项。

---

## 助手能力与真实边界

| 助手 | 接入方式 | 原生结果回传 | 多轮续聊 | 审批门禁 | 急停可确认度 |
|---|---|:---:|:---:|---|---|
| **GPT / Codex** | 本机 `codex.exe` (`exec --json` / `resume`) | 是 | 是（同 `thread_id`） | 必须显式配置有效工作目录；切 `danger-full-access` 需 `409` + PIN | 托管子进程树终止并等待退出（**可确认**） |
| **Freefall 控屏** | 本机 `freefall-brain` HMAC Owner WebSocket | 是 | 是（回答追问续跑） | 默认 `dry-run`；切 `drive` 需 `409` + PIN；敏感操作发手机实时审批 | 本机封锁 + WS nack + 控制信道 `stop` + 杀进程树（失联时诚实报 `partial`） |
| **Antigravity** | `ConversationService` API / `agy.exe` CLI | 文本回读 / CLI | 否 | 桌面快捷启动受 `StopGate` 保护 | CLI 可确认终止；`conversation_api` 无远端撤回接口，标为 `stale_unknown` |
| **DeepSeek / WorkBuddy / 豆包** | 前台进程核验后的窗口接力 | 否（`copied` / `sent_unconfirmed`） | 否 | 防误发门禁：拒绝向微信/浏览器/终端等非目标进程粘贴 | 急停阻断复制→粘贴与粘贴→回车；已发出的回车无法撤回 |

> 画面静默监测（`window.ready`）仅提示“画面暂时稳定，点开查看（不代表任务已完成）”，永不伪造任务完成状态。

---

## 演示素材占位

> 真机演示 GIF 目录位于 [`docs/media/`](docs/media/README.md)。录完 3 条 8–12 秒手机实录后按其中的 `ffmpeg` 命令转换并放入对应文件名即可直接展示：

| 手机驾驶舱与窗口视口 | 高风险 409 审批与 PIN | 锁屏一键急停与恢复 |
|---|---|---|
| *`docs/media/demo-cockpit.gif`* | *`docs/media/demo-approval.gif`* | *`docs/media/demo-estop.gif`* |

---

## 快速上手

### 环境前置

- **系统**：Windows 10 / 11（64 位），已登录且未锁定的交互桌面。
- **Python**：Python `3.11+`。
- **可选组件**（缺失会在启动与 `info` 中清晰提示，不会阻止运行）：
  - **Codex CLI**（`codex.exe`，已登录 ChatGPT 账号）
  - **Freefall Desktop**（启用视觉控屏与高危操作审批）
  - **cloudflared**（开启 Cloudflare HTTPS 外网穿透）
  - **离线 SenseVoice 模型**（开启局域网离线语音转文字）

### 1. 安装

#### 方式 A：使用 Wheel 包安装（推荐用于干净主机）

```powershell
py -3.11 -m venv "$env:USERPROFILE\freefall-pilot-venv"
& "$env:USERPROFILE\freefall-pilot-venv\Scripts\Activate.ps1"
python -m pip install --upgrade pip
pip install .\freefall_pilot-0.4.12-py3-none-any.whl

freefall-pilot --version
freefall-pilot info
```

#### 方式 B：从源码安装（开发 / 贡献者）

```powershell
git clone https://github.com/regret-1029/freefall-pilot.git
cd freefall-pilot

py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev]"

# 一键环境体检
.\scripts\start_pilot.ps1 -Check
```

### 2. 首次安全配置（工作目录与 PIN）

```powershell
# 交互式初始化向导（配置 Codex 工作目录 + 可选 4–32 位安全 PIN）
.\scripts\start_pilot.ps1 -Setup

# 或直接用命令行配置：
freefall-pilot set-workdir "C:\Projects\my-workspace"
freefall-pilot set-pin
```

### 3. 启动服务并扫码配对

```powershell
# 局域网启动（0.0.0.0:8790）并自动在本机打开 http://127.0.0.1:8790/pair
.\scripts\start_pilot.ps1 -Lan -OpenPair

# 若未安装 Freefall Brain，可加 -NoBrain 仅运行 Codex / Antigravity / 窗口接力 / 控屏
.\scripts\start_pilot.ps1 -Lan -OpenPair -NoBrain
```

1. 在电脑浏览器打开 `http://127.0.0.1:8790/pair`（仅限本机回环访问）。
2. **Web PWA（免装 App）**：手机浏览器扫码即用，一次性 5 分钟邀请码用后即焚，令牌存于 `HttpOnly; SameSite=Strict` Cookie。
3. **Android 原生 App**：构建或放置 `dist/freefall-pilot.apk` 后，`/pair` 会展示版本号、构建类型与 SHA-256，安装后点击「扫码连接」即可。

---

## Android 原生客户端与 PWA 驾驶舱

- **Android 原生 App**（`android/`，Kotlin + Jetpack Compose + Material 3）：
  - 模块化 UI（`Horizon`、`RemoteDisplay`、`ControlDeck`、`ActivitySpace`、`MessageDock`、`PilotSheets`、`Pairing`）。
  - Android Keystore（AES-256-GCM）硬件级加密保存设备令牌与低权限急停令牌。
  - 前台 SSE 常驻通知栏 + 锁屏一键急停。
  - 状态探测、SSE 重连与锁屏急停全链路支持 **局域网 ↔ 公网 HTTPS 自动故障切换**。

### 构建与测试 Android APK

需要 **JDK 17** 与 **Android SDK（`compileSdk 36` / `minSdk 26`）**：

```powershell
cd android

# 运行 JVM 单元测试（基于 MockWebServer，无需模拟器）
.\gradlew.bat testDebugUnitTest --no-daemon

# 构建 Debug 内测包
.\gradlew.bat assembleDebug --no-daemon
```

> **正式发布签名**：严禁把 `.jks` / `.keystore` 或口令提交到 Git。公开发布前请通过本机环境变量或未入库的 `keystore.properties` 配置 `signingConfigs.release` 再执行 `assembleRelease`。缺少正式签名密钥时，服务端会自动将其明确标为 `debug 内测包`。

---

## 自动化测试

```powershell
# 1. Python 隔离回归测试（不依赖外部登录，不操作真实桌面）
python -B -m pytest -q -p no:cacheprovider -k "not real_windows and not real_freefall and not live_codex"

# 2. Web 前端语法校验
node --check pilot/web/app.js

# 3. Android JVM 单元测试
cd android
.\gradlew.bat testDebugUnitTest --no-daemon
```

---

## 可选：登录自启（非 Windows 服务）与卸载

```powershell
# 注册当前用户交互式登录自启任务（严禁以 Windows 服务运行）
.\scripts\install_autostart.ps1 -Lan

# 取消登录自启
.\scripts\uninstall_autostart.ps1

# 卸载（如需清空历史任务与配置，再手动删除 %USERPROFILE%\.freefall-pilot）
pip uninstall -y freefall-pilot
```

---

## 安全策略、贡献与开源协议

- **安全模型与漏洞披露**：详见 [SECURITY.md](SECURITY.md)
- **模块架构与贡献指南**：详见 [CONTRIBUTING.md](CONTRIBUTING.md)
- **版本变更记录**：详见 [CHANGELOG.md](CHANGELOG.md)
- **开源协议**：本项目采用 [MIT License](LICENSE)
