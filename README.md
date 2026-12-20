# 掌舵 · Freefall Pilot (`v0.4.3`)

Windows 桌面 AI 任务与实时看屏的手机驾驶舱：在手机端派发任务、审核高风险操作、查看任务进度与明确回执、随时急停并恢复控制。

> **交互桌面前提**：Windows 抓屏、剪贴板、窗口置顶与键鼠控制均依赖**当前已登录且未锁定的交互桌面会话**。锁屏界面、UAC 提权窗口以及 Session 0（Windows 服务）无法抓屏或注入输入。请勿将本程序注册为 Windows 服务。

---

## 1. 助手能力与真实边界（不含已移除的 Claude Code）

| 助手 | 接入方式 | 原生结果回传 | 多轮续聊 | 审批门禁 | 急停可确认度 | 默认权限 / 限制 |
|---|---|---|---|---|---|---|
| **GPT / Codex** | 本机 `codex.exe` (`exec --json` / `resume`) | 是（返回文本与退出状态） | 是（同会话 `thread_id`） | 切 `danger-full-access` 需 `409` + PIN | 托管子进程树终止，可确认退出 | 默认 `workspace-write`；支持 `read-only`；**必须显式配置有效工作目录**；截图默认关闭、需单次预览固定 |
| **Freefall 控屏** | 本机 `freefall-brain` WebSocket Owner + 控制信道 | 是（演练 `previewed` / `needs_input` / 实操回复） | 是（回答追问续跑） | 高风险点击/输入由 Brain 发起实时手机确认；切 `drive` 需 `409` + PIN | 本机封锁 + `KillSwitch` + 控制信道 `stop`；Brain 失联时诚实标为 `partial` 与 `stale_unknown` | 默认 `dry-run`（仅演练，零真实启动/键鼠操作） |
| **Antigravity** | 本机 `ConversationService` 或 `agy.exe` CLI | 仅确认已投递或 CLI 退出 | 否 | 桌面快捷启动受全局急停门禁保护 | `conversation_api` 无远端取消接口，急停后标为 `stale_unknown` 提示核查；CLI 子进程可确认终止 | 允许在真实桌面打开明确请求的网页/软件（急停锁定期间拒绝） |
| **DeepSeek (DSH)** | 窗口接力（核验前台后粘贴） | 否（`copied` / `sent_unconfirmed`） | 否 | 内置防误发门禁：拒绝向微信/浏览器/终端等非目标进程粘贴 | 急停立即阻断复制后粘贴与粘贴后回车；已发出的回车无法撤回 | 支持“仅复制”或“核对前台后自动粘贴发送” |
| **WorkBuddy** | 窗口接力（核验前台后粘贴） | 否（`copied` / `sent_unconfirmed`） | 否 | 同上 | 同上 | 同上 |
| **豆包 (Doubao)** | 窗口接力（核验前台后粘贴） | 否（`copied` / `sent_unconfirmed`） | 否 | 同上 | 同上 | 同上 |

> **说明**：画面静默监测（`window.ready`）仅提示“画面暂时稳定，点开查看（不代表任务已完成）”，不会把任何任务改成“已完成”。

---

## 2. 全新 Windows 电脑安装指南（从零开始，无 `.venv`）

### 前置条件

- **操作系统**：Windows 10 / 11（64 位），已登录且未锁定的交互桌面。
- **Python**：Python `3.11` 或更高版本（安装时勾选 *Add Python to PATH*）。
- **可选组件**（缺少时会在启动与 `info` 命令中明确提示受影响的功能，不会阻止启动）：
  - **Codex CLI**（`codex.exe` 已安装并完成账号登录）：启用 GPT/Codex 多轮任务。
  - **Freefall Desktop**（默认 `%USERPROFILE%\.freefall-app\PFiles64\Freefall`）：启用 Freefall 视觉控屏与操作审批。
  - **cloudflared**（`%USERPROFILE%\.voice-ai-launcher\bin\cloudflared.exe`）：启用 Cloudflare HTTPS 外网穿透。
  - **离线 SenseVoice 模型**（或本地 `voice-ai-launcher`）：启用手机端离线语音转文字。

### 方式 A：使用正式安装包（Wheel）安装（推荐）

```powershell
# 1. 创建独立虚拟环境（在任意目录，无需源码仓库）
py -3.11 -m venv "$env:USERPROFILE\freefall-pilot-venv"
& "$env:USERPROFILE\freefall-pilot-venv\Scripts\Activate.ps1"

# 2. 安装构建好的 wheel 包
python -m pip install --upgrade pip
pip install .\freefall_pilot-0.4.3-py3-none-any.whl

# 3. 核对版本与本机环境提示
freefall-pilot --version
freefall-pilot info
```

### 方式 B：从源码仓库安装（开发 / 贡献者）

```powershell
git clone <你的仓库地址> freefall-pilot
cd freefall-pilot

# 使用 Python 内置 venv（或 uv venv --python 3.11）
py -3.11 -m venv .venv
& ".\.venv\Scripts\Activate.ps1"
python -m pip install --upgrade pip
pip install -e ".[dev]"

freefall-pilot info
```

---

## 3. 首次配置、启动、扫码配对与日常管理

### 步骤 1：显式设置工作目录与安全 PIN

```powershell
# 为 Codex 任务设置允许访问的工作目录（默认留空，防止隐式扩大到用户主目录）
freefall-pilot set-workdir "D:\Projects\my-workspace"

# 设置 4–32 位高风险操作确认 PIN（强烈建议）
freefall-pilot set-pin
```

### 步骤 2：启动服务并打开配对页

```powershell
# 局域网启动（监听 0.0.0.0:8790）并自动在本机打开 http://127.0.0.1:8790/pair
freefall-pilot serve --lan --open-pair

# 如未安装 Freefall Brain，也可加 --no-brain 仅使用 Codex / 窗口接力 / 看屏遥控
freefall-pilot serve --lan --open-pair --no-brain

# 若从源码目录运行，也可使用辅助脚本
.\scripts\start_pilot.ps1 -Lan -OpenPair
```

> 首次在局域网启动时，若 Windows 防火墙弹窗，请允许**专用网络（家庭 Wi-Fi）**访问端口 `8790`。

### 步骤 3：手机扫码配对（Web 或 Android App）

1. 在电脑浏览器打开 `http://127.0.0.1:8790/pair`（仅允许本机回环访问）。
2. **使用 Web 驾驶舱（免装 App）**：用手机浏览器（Chrome / Edge / 系统浏览器）扫描「1. 手机扫码配对」二维码，一次性 5 分钟配对码用后即焚，会话令牌存入 `HttpOnly; SameSite=Strict` Cookie。
3. **使用 Android 原生 App（可选）**。若 `dist/freefall-pilot.apk` 或 `%USERPROFILE%\.freefall-pilot\freefall-pilot.apk` 已就绪，`/pair` 会展示包版本、构建类型和 SHA-256 哈希。安装后打开掌舵，点「扫码连接」，扫描电脑上的配对二维码。若未提供 APK，可使用手机浏览器进入 Web 驾驶舱。

### Android 操作速查

| 想做什么 | 入口 |
| --- | --- |
| 查看电脑画面 | 点设备名选择整屏或窗口区域。双指缩放，放大后拖动查看细节，右上角可进入全屏。点状态文字刷新画面。 |
| 操作电脑 | 「点按」开启时，轻点、双击、长按分别对应左键单击、双击、右键。也可点「触控板」移动鼠标。 |
| 给电脑输入文字 | 点画面下方的「键盘」，输入后选「输入」或「并回车」。再点「键盘」收起。 |
| 给 AI 发消息 | 点底部助手名切换接收方。点语音键左侧的键盘图标打字，或按住说话、上滑取消。默认先转成文字供核对。 |
| 查看任务和切换外观 | 点右上角时钟查看任务记录，展开可读完整回复。点齿轮进入设置，切换深色模式或调整语音偏好。 |

### 取消配对 / 吊销设备

- **在电脑端**：打开 `http://127.0.0.1:8790/pair`，在「3. 已配对设备」中点击对应设备的「吊销」，该设备令牌立即失效。
- **在 Android 手机端**，点右上角「设置」→「取消配对」，再确认断开。

### 数据、配置与日志位置

- 默认数据与配置目录：`%USERPROFILE%\.freefall-pilot\`
  - `config.json`：运行配置（内部密钥与急停令牌使用 Windows DPAPI 加密存储，不存明文）。
  - `pilot.sqlite`：任务账本、设备表、待审批项与审计日志（不记录截图内容、PIN 或明文令牌）。
- 上传的手机文件保存目录：`%USERPROFILE%\Downloads\PilotUploads\`。
- 运行日志直接输出到启动终端的标准输出/标准错误（使用 `-v` 可开启 `DEBUG` 级别日志）。

### 可选：登录自启（非 Windows 服务）与卸载

```powershell
# 可选：注册当前用户“登录时触发”的交互式计划任务（非 Windows 服务）
.\scripts\install_autostart.ps1 -Lan

# 取消登录自启
Unregister-ScheduledTask -TaskName "FreefallPilot" -Confirm:$false

# 完全卸载
pip uninstall -y freefall-pilot
# 若不再保留历史任务、配对记录与配置，可手动删除：
# Remove-Item -Recurse -Force "$env:USERPROFILE\.freefall-pilot"
```

---

## 4. 安全边界与急停说明

- **急停生效边界**。点击手机「急停」或通知栏急停按钮后，服务端会尝试封锁新的电脑操作、取消待审批项，并停止托管进程及 Freefall Brain。已转交给外部应用的任务可能继续运行。恢复前请核对电脑状态，再由已配对设备点「恢复控制」（`POST /api/v1/resume`，拒绝 `X-Stop-Token`）。
- **诚实回执**：仅当本机拦截且所有相关执行方均确认停止时返回 `stop_status = "confirmed"`；若外部应用或 Brain 失联无法确认，返回 `partial` 并将未确认任务标记为 `stale_unknown` 提示人工核查。
- **截图范围与默认关闭**。新建、续聊和语音提交均**默认不附图**。给 Codex 附图时，在 Android 底部点图片加号，或在网页点「预览附图」。点手机上的缩略图可以放大核对内容，点叉可移除。窗口模式截取的是桌面区域，可能包含遮挡该窗口的其他内容。目标窗口关闭或最小化时暂停采集与点屏。
- **公网穿透降级**：通过 Cloudflare Quick Tunnel 访问时，默认禁用直接键鼠注入、高风险系统命令、Freefall `drive` 模式以及 Codex `danger-full-access`。

---

## 5. Android APK 可复现构建指南

### 构建工具版本

- **JDK**：17（如 Eclipse Temurin JDK 17）
- **Gradle**：`8.11.1`（Android Gradle Plugin `8.7.3`，Kotlin `2.0.21`）
- **Android SDK**：`compileSdk 36` / `targetSdk 36` / `minSdk 26` / `build-tools 36.0.0`

### 构建调试内测包（Debug APK）

```powershell
$env:JAVA_HOME = "C:\Program Files\Eclipse Adoptium\jdk-17.0.20.101-hotspot"
$env:ANDROID_HOME = "D:\AndroidSdk"

cd android
# 若本机未配 gradle wrapper，可使用本地安装的 Gradle 8.11.1：
gradle assembleDebug --no-daemon

# 复制到服务端分发目录并记录哈希（仅用于小范围内测，明确标为 debug 内测包）
Copy-Item "app\build\outputs\apk\debug\app-debug.apk" "..\dist\freefall-pilot.apk" -Force
Get-FileHash "..\dist\freefall-pilot.apk" -Algorithm SHA256
```

### 构建正式签名发布包（Release APK）

- 请在本机独立保管你的正式签名密钥库（`.jks` / `.keystore`），**严禁把密钥库或口令提交到 Git 仓库**。
- 在 `android/app/build.gradle.kts` 中通过本地环境变量或未入库的 `keystore.properties` 配置 `signingConfigs.release` 后运行 `gradle assembleRelease --no-daemon`，核对签名（`apksigner verify --print-certs`）、版本号（`aapt2 dump badging`）和 SHA-256，并在 `dist/freefall-pilot.apk.json` 中记录 `"build_type": "release"`。
- 缺少正式签名密钥时，请明确作为 **debug 内测包** 分发，不要伪称正式签名发布包。

---

## 6. 自动化测试

```powershell
# 运行隔离回归测试（无需外部登录账号、不抓真实桌面）
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider -k "not real_windows and not real_freefall and not live_codex"

# 构建 wheel 包（需 uv 或 build 模块）
uv build --wheel
```
