# freefall-pilot（掌舵）

Windows 桌面智能体 **Freefall v0.3.0** 的手机任务驾驶舱：派任务、实时审批、回答续跑、毫秒急停、看屏幕与分级系统遥控。

## 核心架构（基于本机 Freefall v0.3.0 源码核实）

Windows 版 Freefall 预览包没有常驻 GUI 客户端，仅靠 MCP 会回退至本地 `dry-run`。`freefall-pilot` 直接以 **Owner WebSocket 客户端**身份启动并接管 `freefall-brain`（端口 `8769`，避开 `8765` 冲突），完成 HMAC 双向所有权握手，从而获得：

1. **真实手机远程审批（无需等待上游 PR）**：实时接收 Brain 推送的 `confirm.request`（含操作摘要与 60 秒倒计时），手机端批准/拒绝后直接回传 `confirm.reply`。
2. **实时事件与单路抓屏**：同一套屏幕抓帧同时喂给 Freefall Brain（`>BdI` 二进制头 + JPEG）与手机 MJPEG 流；WebSocket 实时事件叠加本地控制信道 `task_status` 精确区分 `completed` 与 `needs_input`。
3. **默认安全 + 显式授权执行**：默认启动为 `dry-run`（只规划不操作）；切至 `drive` 实操模式需二次确认（若设置了 PIN 需校验 PIN），且安全门 `confirmations=True` 始终开启；`open "应用名"` 自动对接现有 `voice-ai-launcher` 的 162 应用索引。
4. **多层急停**：本地 `KillSwitch` 立即中断 + 释放所有按住的键鼠 + 拒绝所有待批确认 + 发送 `computer.input.nack` + 控制信道 `stop()` + 2 秒超时杀进程树兜底，并自动回落 `dry-run`。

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
