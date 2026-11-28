# 在 Mac 上连接自己的 Dot 和 iPhone 微信

Mac 运行 bridge 和官方 Tunnel，iPhone 用微信扫码和收发消息。Mac 必须联网、保持唤醒，并登录运行 LaunchAgent 的 macOS 用户。准备个人 Dot 的私人插件、MCP Events 权限，以及属于自己账号的 Tunnel ID 和运行密钥。[OpenAI Tunnel 指南](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)

## 首次安装

从完整的本项目源码目录运行下面的命令。macOS 会限制登录服务访问「桌面」「文稿」和「下载」等目录，建议先把这份修改过的源码放在固定的用户应用目录，在那里创建虚拟环境。下面的复制命令用于全新安装，目标目录已存在时应使用现有安装。Python 需要 3.11 或更高。标准安装使用 uv 和官方 Homebrew Tunnel 客户端。[Tunnel 在 Mac 上的安装说明](https://github.com/openai/tunnel-client#install-with-homebrew)

```bash
WDB_SOURCE="$HOME/.local/share/wechat-dot-app"
mkdir -p "$HOME/.local/share"
mkdir -m 700 "$WDB_SOURCE" && rsync -a --exclude=.git --exclude=.venv ./ "$WDB_SOURCE/"
cd "$WDB_SOURCE"
brew install uv openai/tools/tunnel-client
uv sync --locked --all-extras
```

在 macOS Terminal（zsh）内设置路径，输入自己在控制台看到的 Tunnel ID。密钥由脚本隐藏输入；已有权限为 0600 的密钥文件时，可直接把 `WDB_KEY_FILE` 指向它，跳过保存命令。这里使用较短的状态目录，便于 macOS 创建 Unix socket。

```bash
WDB_CONFIG="$HOME/.config/wechat-dot-bridge"
WDB_STATE="$HOME/.local/share/wdb"
WDB_KEY_FILE="$WDB_CONFIG/tunnel-runtime-key"
WDB_BIN="$HOME/.local/bin/wechat-dot-bridge"
WDB_PLIST="$WDB_CONFIG/org.wechat-dot-bridge.tunnel.plist"
WDB_DOMAIN="gui/$(id -u)"
read 'WDB_TUNNEL_ID?Tunnel ID: '
.venv/bin/python scripts/save_runtime_key.py --path "$WDB_KEY_FILE"
.venv/bin/python scripts/install_local.py --service-manager launchd \
  --source-dir "$WDB_SOURCE" --state-dir "$WDB_STATE" --config-dir "$WDB_CONFIG" \
  --tunnel-bin "$(command -v tunnel-client)" --tunnel-id "$WDB_TUNNEL_ID" --key-file "$WDB_KEY_FILE"
plutil -lint "$WDB_PLIST"
```

安装器在私人目录生成 plist、bridge 配置和 Tunnel profile，安装阶段不加载服务。一个 Tunnel 实例负责启动 bridge 的 MCP 子进程。若已有服务在用同一 Tunnel 或微信绑定，请在切换前停用旧实例。

Mac 上的 Python 如果缺少默认 OpenSSL 根证书文件和目录，bridge 会在当前进程中使用锁定依赖 certifi 的根证书。自定义的 `SSL_CERT_FILE` 或 `SSL_CERT_DIR` 优先；微信登录和 Tunnel 下的 bridge 使用相同的校验逻辑。

## 微信绑定与 Dot 订阅

先在当前 Terminal 生成二维码。用 iPhone 微信扫一扫并确认，然后查询结果。

```bash
"$WDB_BIN" --config "$WDB_CONFIG/bridge.json" login-start
.venv/bin/python scripts/render_login_qr.py --state-dir "$WDB_STATE" --output "$WDB_STATE/weixin-login-qr.png"
open "$WDB_STATE/weixin-login-qr.png"
"$WDB_BIN" --config "$WDB_CONFIG/bridge.json" login-poll
```

登录结果为 `confirmed` 后，微信绑定已存入私人状态目录。需要额外确认、导入旧绑定或重取二维码时，参见[微信登录说明](INSTALL.md#3-导入绑定或扫码)。

加载当前登录用户的 LaunchAgent，让 Tunnel 上线。微信接收在首次配置期间保持暂停。

```bash
launchctl bootstrap "$WDB_DOMAIN" "$WDB_PLIST"
.venv/bin/python scripts/check_runtime.py --state-dir "$WDB_STATE" \
  --config "$WDB_CONFIG/bridge.json" --key-file "$WDB_KEY_FILE"
```

等到 `tunnel_ready` 为 true，再按 [Dot 插件与订阅说明](DOT_SETUP.md) 把插件加入原来的 Dot、核验 callback 主机并刷新事件定义。让 Dot 用 `{"inline_text":true}` 订阅 `weixin.message`。要修改配置时，用下面的 `bootout` 停进程，修改后 `bootstrap` 重新加载。确认订阅有效、只有这一个接收者，再开启微信接收。

```bash
launchctl bootout "$WDB_DOMAIN/org.wechat-dot-bridge.tunnel"
"$WDB_BIN" --config "$WDB_CONFIG/bridge.json" resume --confirm-single-consumer
launchctl bootstrap "$WDB_DOMAIN" "$WDB_PLIST"
```

在 iPhone 发一条短文字，等待同一聊天中出现实际回复。可用 `"$WDB_BIN" --config "$WDB_CONFIG/bridge.json" latency --limit 3` 查看最近几条的服务器分段耗时。

## 停止与登录自启

`launchctl bootout "$WDB_DOMAIN/org.wechat-dot-bridge.tunnel"` 停止本次登录会话的服务。需要登录后自动运行时，在验收完成后安装同一份 plist。以下命令不覆盖同名文件。

```bash
WDB_AUTOSTART="$HOME/Library/LaunchAgents/org.wechat-dot-bridge.tunnel.plist"
mkdir -p "$HOME/Library/LaunchAgents"
cp -n "$WDB_PLIST" "$WDB_AUTOSTART"
```

下次登录后可以用 `launchctl print "$WDB_DOMAIN/org.wechat-dot-bridge.tunnel"` 查看状态。取消登录自启时，移走创建的 `$WDB_AUTOSTART`，再用上面的 `bootout` 停止当前实例。Mac 睡眠期间 bridge 会暂停，唤醒联网后 Tunnel 会尝试重新连接。

## 在 Mac 上验证修改

在源码目录运行完整测试。使用位于 `/private/tmp` 的短路径，兼容 macOS 的 Unix socket 长度限制以及 bridge 对状态目录符号链接的检查。

```bash
WDB_TEST_TMP=$(mktemp -d /private/tmp/wdb-tests.XXXXXX)
TMPDIR="$WDB_TEST_TMP" .venv/bin/python -m unittest discover -s tests
rmdir "$WDB_TEST_TMP"
.venv/bin/python scripts/benchmark_text.py --pairs 50
```

离线基准和手机实测的计时范围分别见[首条与连续追问的延迟](LATENCY.md)。
