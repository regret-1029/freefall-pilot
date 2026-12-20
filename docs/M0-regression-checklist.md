# M0 前置回归清单（现有 voice-ai-launcher 8787 控制台）

在启用 `freefall-pilot` 及修改 `voice-ai-launcher` 后，逐项核验：

| # | 检查项 | 预期 | 结果 | 备注 |
|---|---|---|---|---|
| 1 | `GET /?k=<token>` 打开主页 | 200 HTML 且自动写入 `vl_session` HttpOnly Cookie | [ ] | |
| 2 | `GET /pair` 与 `GET /qr.png` | 二维码与配对页正常渲染 | [ ] | |
| 3 | `GET /api/status`（仅带 Cookie 或 `X-Token`） | 200 JSON，含屏幕尺寸与状态 | [ ] | |
| 4 | `GET /shot.jpg` | 200 JPEG 截图 | [ ] | |
| 5 | `GET /stream.mjpg` | 连续画面正常播放 | [ ] | |
| 6 | `POST /api/command`（打开应用 / 调音量 / 剪贴板） | 正常执行 | [ ] | |
| 7 | `POST /api/transcribe`（新增只转写接口） | 返回 `{ok, text}` 且**不执行任何动作** | [ ] | |
| 8 | `POST /api/command` 触发 Freefall（pilot 离线时） | 返回失败并提示“阻止远程弹终端”，电脑不弹 PowerShell | [ ] | |
| 9 | `POST /api/command` 触发 Freefall（pilot 在线时） | 改道进入 pilot 账本并正常派发 | [ ] | |
| 10 | `POST /api/input`（点击/拖动/滚轮/中文与 emoji 代理对） | 注入正常 | [ ] | |
| 11 | `remote.bind = "loopback"` 模式 | 仅监听 `127.0.0.1:8787`，局域网无法直连 | [ ] | |
| 12 | `POST /api/rotate_token`（本机调用） | 成功轮换令牌，旧令牌失效 | [ ] | |
