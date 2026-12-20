# freefall-pilot（掌舵）

Windows 桌面智能体 **Freefall v0.3.0** 的手机任务驾驶舱：派任务、实时审批、回答续跑、毫秒急停、看屏幕与分级系统遥控。

## 核心架构（冷启动一键唤醒 + 多聪明大脑热接管）

1. **冷启动一键唤醒（零 GPU、100ms 响应）**：
   电脑刚开机、啥 AI 工具都没开时，手机打开驾驶舱顶部唤醒栏，一键启动或置顶 **Antigravity / ChatGPT(Codex) / DeepSeek Harness(DSH) / WorkBuddy / 豆包 / Claude / CC Switch（15732 代理） / Ollama**，并实时显示各应用运行状态。
2. **多聪明大脑热切换接管（手机顶部下拉框随时切换）**：
   - **GPT / Codex（原生流式，零 API 费）**：自动定位本机已登录 ChatGPT 订阅的 `codex.exe`，支持 `--json` 实时流式推送、可选 `-i` 自动附带当前桌面截图，以及 `exec resume` 多轮续聊；默认安全沙箱 `workspace-write`，切全权限 `danger-full-access` 需 `409` 二次确认 + PIN。
   - **Antigravity（我）**：自动优先走 `agy.exe` CLI 或 `ConversationService` 原生会话接口（由 Antigravity 调 CUA / Freefall / 终端执行任务），未就绪时无缝降级为窗口接力。
   - **Claude Code**：原生接入本机 `claude.exe`（`stream-json` + `--resume`）。
   - **Freefall 视觉控屏（Owner WebSocket 客户端）**：直接接管 `freefall-brain`（端口 `8769`，避开 `8765` 冲突），完成 HMAC 双向握手，实时接收 `confirm.request` 并在手机审批后回传 `confirm.reply`。
   - **DeepSeek Harness / WorkBuddy / 豆包（窗口接力）**：唤醒并置顶窗口、将指令写入 Unicode 剪贴板，支持配合实时屏幕窗可选自动粘贴发送。
3. **全局统一急停**：顶部红色「急停」同时中止 Freefall Brain（`KillSwitch` + 释放所有键鼠 + 取消待审批项 + WS `nack` + 控制信道 `stop` + 杀进程树兜底）及所有运行中的 Codex/Claude/Antigravity 子进程，并将 `drive` 与 `danger-full-access` 自动降级回安全模式。

## 快速启动

```powershell
# 1. 查看环境
.\.venv\Scripts\python.exe -m pilot.cli info

# 2. 建议先设置高风险操作确认 PIN
.\.venv\Scripts\python.exe -m pilot.cli set-pin

# 3. 局域网启动并打开本机二维码配对页
.\scripts\start_pilot.ps1 -Lan -OpenPair

# 可选：同时开启 Cloudflare Quick HTTPS 穿透（公网模式下高风险系统命令与 drive 模式默认禁用）
.\scripts\start_pilot.ps1 -Tunnel -OpenPair
```

## 注册登录自启（非 Windows 服务）

```powershell
.\scripts\install_autostart.ps1 -Lan -IncludeVoiceLauncher
```

> 故意不注册为 Windows 服务：Session 0 看不到交互桌面，会导致抓屏失效。重启电脑后需登录用户会话才会启动。

## 安全边界（只写兑现得了的保护）

- 配对采用 5 分钟一次性 QR 邀请码，配对成功后立即从 URL 移除并写入 `HttpOnly; SameSite=Strict` Cookie；支持单设备吊销。
- 推送通知中的「急停」按钮只携带仅限 `POST /api/v1/stop` 的低权限令牌 `X-Stop-Token`。
- `pilot` 自有系统命令面具备不可绕过黑名单与高风险 `409` 二次确认（shell、关机/重启/锁屏、杀进程、删除）。
- 锁屏 / UAC 安全桌面与管理员提权窗口无法抓屏或注入输入，v0.1 要求被控会话保持解锁（活跃期间自动调用 `SetThreadExecutionState` 防睡眠与防熄屏）。
- 禁止向公共 `ntfy.sh` 发送截图或令牌；如需离线推送请部署自建 ntfy。

## 测试

```powershell
.\.venv\Scripts\pytest.exe -v
```
