# WeChat Dot Bridge

为本机 webhook 和自动化提供微信通知接口，也支持在微信里和已有的 OpenAI dot 聊天。

你发来文字、图片或文件，桥接把来信交给 dot，再把它的回复送回同一个微信对话。模型能力仍由原 dot 提供，桥接本身只负责消息收发。

## macOS 低延迟版

这个 fork 基于 [cd233ljx/wechat-dot-bridge](https://github.com/cd233ljx/wechat-dot-bridge)。在 macOS 上启用 `inline_text` 后，短文字可以随事件直接送进已有 Dot。按接入说明配置好 `wait_for_weixin_followup`，Dot 发完首条回复后可以在同一轮等 30 秒，接住一条纯文字追问，省去一次 webhook 唤醒。等待超时后的消息仍按原流程送达。[配置方法](docs/DOT_SETUP.md)

用同一个 Dot、GPT-6.2 Sol 轻度推理和同一部 iPhone 测试，两种模式各测一组短问答。从 Mac 收到追问到微信接口受理最终回复，逐条唤醒用了 **33.92 秒**，同轮等待用了 **5.64 秒**。两组首条分别用了 11.68 秒和 15.85 秒，追问间隔也不同。[分段计时与复测步骤](docs/LATENCY.md)

## 从本机发通知

已有桥接服务会在私有状态目录创建 `notify.sock`。调用方只需提交事件的唯一键和消息正文：

```bash
curl --unix-socket "$WDB_STATE/notify.sock" http://localhost/v1/notifications \
  -H 'Content-Type: application/json' -H 'Idempotency-Key: backup-2026-01-01' \
  -d '{"text":"服务器备份完成"}'
```

返回的 ID 可用来查询发送状态。只使用通知接口时，完成微信绑定后用 `serve-local` 启动，无需 dot 或 Tunnel。[本机接口与启动说明](docs/NOTIFICATIONS.md)

## 能做什么

- 文字聊天，同一条来信可以先回进度，再回结果；长回复自动分段。
- 收取和回传图片、文件、视频，读取文本附件，处理引用内容。
- 接收微信语音及平台提供的转写；其他音频转换需要可选编解码器。
- 保存待处理消息和发送状态，提供输入提示、备份与故障恢复。

此版本基于 **0.1.0**，支持 macOS / launchd 和 Linux / systemd，用于本人单账号私聊。具体能力和微信端确认情况见 [能力说明](docs/CAPABILITIES.md)。

## 开始使用

接入 dot 聊天需要已有 dot、个人开发者插件权限，以及仅自己可用的 [Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels) 和 [MCP Events](https://developers.openai.com/plugins/build/mcp-events) 能力。先确认账户具备这些条件，再准备 Python 3.11+ 和 uv。

在源码目录安装锁定的依赖：

```bash
uv sync --locked --all-extras
```

Mac 用户可按[原生安装说明](docs/MACOS.md)配置 launchd，Linux 用户可按[安装指南](docs/INSTALL.md)配置 systemd。绑定微信后，按 [Dot 接入说明](docs/DOT_SETUP.md)订阅事件。订阅时开启 `inline_text`，普通短文字会随事件送到 Dot。首条消息与连续追问的测量方法见[延迟测试](docs/LATENCY.md)。安装脚本会生成配置，服务由你确认后启动。

插件应只供自己使用。消息和附件保存在本机私有目录；dot 读取后的内容仍会进入你的 OpenAI 会话。发送结果不确定时会保留 `uncertain`，由你核对后处理。

## 文档

- [安装](docs/INSTALL.md) · [连接 dot 与工具清单](docs/DOT_SETUP.md)
- [排查、升级和备份](docs/OPERATIONS.md) · [微信端验收](docs/ACCEPTANCE.md)
- [贡献指南](CONTRIBUTING.md) · [变更记录](CHANGELOG.md) · [安全报告](SECURITY.md)

## 实现与致谢

Python、官方 MCP SDK、AnyIO、HTTPCore、Standard Webhooks 和 SQLite 负责协议与运行机制，依赖版本保存在 `uv.lock`。

微信协议参考 [Tencent/openclaw-weixin](https://github.com/Tencent/openclaw-weixin)，微信通道和会话生命周期参考 [cc-connect](https://github.com/chenhg5/cc-connect) 的固定版本；参考版本、调用链和适配差异见 [上游审查](docs/UPSTREAM_AUDIT.md)。

原创代码采用 [MIT](LICENSE)，第三方来源见 [NOTICE](NOTICE.txt)。本项目与 OpenAI、腾讯无隶属或背书关系。
