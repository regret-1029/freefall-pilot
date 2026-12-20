# M0 自测报告与差距清单（2026-12-20）

所有结果均为本机实测可复算数据，无外推或实验室指标。

## 1. 自动化测试结果（17/17 通过）

执行命令：
```powershell
.\.venv\Scripts\pytest.exe -v -s
```

| 模块 | 用例数 | 结果 | 关键验证点 |
|---|---|---|---|
| `tests/test_brain_protocol.py` | 2 | PASS | 真实拉起本机 `freefall-brain`（端口 18769，HMAC Owner 双向校验通过）、`fake:demo` 任务执行与对账 `active_diff = 0`；**急停 20/20 全部通过**；真实 WebSocket `confirm.request` ↔ `confirm.reply` 往返及急停自动以 `approved=False` 取消待审批项 |
| `tests/test_ledger.py` | 3 | PASS | SQLite 账本生命周期、`external` 任务识别（不计入活跃差异）、断连后 `stale_unknown` 标记（永不自动重提）、一次性邀请码用后即焚、设备吊销、确认项原子单次决议与过期清理 |
| `tests/test_security.py` | 4 | PASS | 黑名单（格式化/删系统盘/删 HKLM/凭据转储/关 Defender）100% 拦截、高风险分级、PBKDF2 PIN 校验、Windows DPAPI 加解密往返、IP 失败限速锁定、禁止向公共 `ntfy.sh` 推送 |
| `tests/test_server_api.py` | 4 | PASS | 未鉴权 401、非本机访问 `/pair` 与 `/api/v1/pin` 403、Cookie 鉴权、低权限 `X-Stop-Token` 仅能调 `/api/v1/stop`、高风险命令 409 + PIN 校验、公网隧道禁用高风险命令与 `drive` 模式、`needs_input` 回答生成子任务（`parent_local_id`）、设备吊销立即生效、429 限速、`voice-ai-launcher` 远程防弹终端及加固验证 |
| `tests/test_win_input.py` | 4 | PASS | 全套 Freefall 规范命令解析、JPEG 像素↔物理屏幕↔65535 坐标映射、`dry-run` 永不注入、`KillSwitch` 立即中止、本机真实 `mss` 抓屏输出合法 JPEG |

## 2. 可复算性能与可靠性数据

- **急停 20/20 实测**（真实 `freefall-brain` 进程，含运行中打断）：
  - 样本数：20，成功：20，失败：0
  - 耗时分布：`p50 = 0ms`，`p95 = 16ms`，`max = 16ms`（第二次复测 `p50 = 0ms`，`p95 = 31ms`，`max = 32ms`）
  - 急停后自动释放按住的键鼠并将 `drive_consent` 回落至 `dry-run`
- **本机真实模型冒烟实测**（`freefall-brain` + 默认 `ollama:qwen3-vl:4b`，`dry-run`）：
  - Brain 握手：`LIVE_CONNECT = True`（`provider = ollama:qwen3-vl:4b`, `decider = local`）
  - 对账差异：`RECONCILE active_diff = 0`
  - **实测暴露的真实环境阻塞项**：本机系统环境变量设置了 `OLLAMA_CONTEXT_LENGTH = 2048`，而 Freefall 单次带截图的系统提示约 **2203 tokens**，导致 Ollama 返回 `HTTP 400: request (2203 tokens) exceeds the available context size (2048 tokens)`。

## 3. 差距清单（进入 M1 / 真机实测前须解决）

1. **Ollama 上下文长度不足（阻塞真机模型测试）**：
   - 现状：`OLLAMA_CONTEXT_LENGTH=2048` 小于单次带图请求（2203 tokens）。
   - 对策（二选一）：
     - 将用户/系统环境变量 `OLLAMA_CONTEXT_LENGTH` 调大到 `8192` 并重启 Ollama；或
     - 启动 pilot 时传 `--provider openai:gpt-5.4`（本机已检测到 `$OPENAI_API_KEY`）。
2. **手机实机网络与体验尚未实测**：
   - 需在本机运行 `.\scripts\start_pilot.ps1 -Lan -OpenPair`，用 Android 手机分别在局域网 Wi-Fi（`http://192.168.1.10:8790`）和点击开启 Cloudflare Quick Tunnel 后的蜂窝网络实测配对、实时画面、审批卡片和急停。
3. **M-1B 10 题真机可行性摸底尚未填表**：
   - 解决差距 #1 后，在 [docs/M-1B-feasibility-matrix.md](M-1B-feasibility-matrix.md) 逐题实测并记录真实做对率。
4. **`voice-ai-launcher` 8787 回归清单（人工项）**：
   - 代码级加固与 `py_compile` 已通过；需启动 `voice_launcher.py` 后按 [docs/M0-regression-checklist.md](M0-regression-checklist.md) 人工逐项打勾。
5. **可选增强（未在 M0 强制安装）**：
   - Tailscale 与自建 ntfy 尚未安装；若后续决定走纯内网 + 离线推送，再按 v4 接入。
