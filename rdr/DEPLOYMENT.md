# RDR 部署与使用手册

本文描述 RDR（Remote Diagnostic Runtime）`1.0.0`（Linux / macOS）的部署、访问与运行边界。

RDR 的定位是远端运行环境：Claude Code、Codex 或工程师留在开发环境做 reasoning、代码阅读和决策，RDR Server 只把真实 Runtime Host 以接近本地 Terminal 的方式暴露出来。RDR 不运行 AI，也不提供 `perf` / `gdb` / OOM 等专用诊断 API。

最短安装与验证路径见 [`GUIDE.md`](GUIDE.md)；能力总览见 [`README.md`](README.md)。

## 1. 部署模型

推荐形态：

```text
Development Environment

Claude Code / Codex / Engineer
            |
            | rdr CLI / RDR Client
            | TCP + access token
            v
------------------------------------------------
Runtime Host

RDR Server                 Main Service
independent process         independent process
     |                           |
     +---- same runtime visibility ----+
     |
     +-- exec / stateful PTY / file
     +-- logs / proc / cgroup
     +-- perf / gdb / core
     +-- localhost metrics when network namespace is shared
```

RDR 可以和主服务一起构建、发布和升级，但应保持独立进程与可诊断的 failure domain。主服务 crash、deadlock、SIGKILL 或 HTTP 不可用时，RDR 应继续工作。

如果 OOM 是主要诊断场景，不要让 RDR 和主服务共享一个会整体被 OOM kill 的 failure domain。部署验收应包含“主服务异常后 RDR 仍可连接”。

## 2. Runtime 要求

Server 与 Client 都需要 Python 3.10+。推荐安装同一个 wheel：

```bash
python3 -m venv /opt/rdr/venv
/opt/rdr/venv/bin/python -m pip install /path/to/rdr_runtime-1.0.0-py3-none-any.whl
```

RDR 核心 runtime 无第三方依赖，但目标环境需要自行提供实际使用的系统工具，例如：

```text
perf
gdb
pidstat
rg
journalctl
```

为了达到 Local Parity，RDR 进程必须拥有真实诊断所需的 visibility 与权限：

- 目标服务 PID / thread 可见
- `/proc` 可见
- cgroup 可见
- 日志目录可见
- core dump、binary、symbols 可见
- `perf` / ptrace / kernel log 所需权限
- 查询 localhost metrics 时能访问对应 network namespace

RDR 不绕过 Linux permission、namespace、ptrace 或 perf policy。

## 3. 网络

默认监听：

```text
0.0.0.0:19090
```

开发环境需要能访问该 TCP 端口，SSH 可以不开。

当前 RDR Protocol 不自带 TLS。应运行在已有可信内部网络边界内，不要直接暴露到公网或不可信网络。

## 4. Access / Token

Access config 只表达允许访问的 token：

```json
{
  "tokens": ["token-a", "token-b"]
}
```

历史配置中的 `enabled` 没有任何 runtime 语义，会被忽略。

默认配置来源：

```text
local:  /etc/rdr/access.json
global: /data/bucket/rdr/access.json
static: RDR_TOKEN at process startup
```

Server effective tokens 是三个来源的并集：

```text
effective tokens
= local.tokens UNION global.tokens UNION static RDR_TOKEN
```

因此：

- 清空某一个文件只撤销该来源，不会覆盖其他来源。
- 要拒绝所有认证，必须保证所有 token 来源都为空。
- local/global 文件支持 watcher 更新；默认每 30 秒检查一次。
- 启动时注入的 `RDR_TOKEN` 是静态来源，修改需要重启进程。
- 文件不存在可以启动；文件存在但非法则启动失败，不静默绕过。
- effective token 为空时 Server 仍可启动并监听，但认证返回 `server token not configured`。

Managed CLI 的 `--token` 仅保留兼容；推荐使用 access config 或 `RDR_TOKEN`，避免 token 出现在 shell history 或启动记录中。

Client token 解析：

显式传入 `--access-config` 时，client 使用指定文件的第一个 token。省略该参数时，client 先读 `RDR_TOKEN`，再读 access config 的第一个 token。需要使用目标 server 的安装脚本恢复 token 时，参见 [从安装脚本恢复 token](GUIDE.md#从安装脚本恢复-token)。

认证失败区分：

- client 本地无可用 token/config：本地配置错误，连接前失败
- server effective token 为空：`server token not configured`
- server 已有 token 但不匹配：`invalid token`

Token revoke 会关闭当前 authenticated connections，并终止 runtime-owned stateful terminals，避免已撤销 credential 留下长期后台 session。

## 5. 启动 Server

### 5.1 前台 / supervisor

```bash
/opt/rdr/venv/bin/rdr-server \
  --host 0.0.0.0 \
  --port 19090 \
  --access-config /etc/rdr/access.json \
  --global-access-config /data/bucket/rdr/access.json \
  --access-poll-seconds 30
```

生产长期运行建议交给 systemd、supervisor 或容器 runtime。

关键要求：

1. RDR 与主服务是独立进程。
2. RDR 异常退出后可由 supervisor 重启。
3. 主服务退出或重启时不要顺带杀掉 RDR。
4. 隔离不能破坏 RDR 对目标 PID、cgroup、日志、binary/core 的 visibility。

### 5.2 Managed Server

无 supervisor 的环境可使用：

```bash
rdr server start
rdr server status
rdr server stop
```

`start` 负责后台进程、pid file、log file 和 listener readiness。无 token 时仍会启动；`status` 会报告：

```text
process: ... alive
listener 127.0.0.1:19090: open
auth: server token not configured
```

并返回 non-zero，以区分“进程已启动”和“已可认证使用”。

### 5.3 Stateful Terminal attachment 数

同一个 stateful terminal 默认允许 **2** 个 active attachment，适合 Agent + human 同时观察或操作。

Server-wide 配置：

```bash
RDR_TERMINAL_MAX_ATTACHMENTS=1 rdr server start
```

前台 server 可显式指定：

```bash
rdr-server --port 19090 --terminal-max-attachments 4
```

需要严格独占 terminal 时设为 `1`。

## 6. Client 与 Agent 发现路径

开发环境安装同一个 wheel，并把 `rdr` 放入 PATH。

CLI 的 Agent-facing discovery 由 help 自己承担：

```bash
rdr --help
rdr connect --help
```

顶层区分两种 execution shape：

```text
stateless: rdr exec / identity / get / put
stateful:  rdr connect
```

一次性远端命令优先：

```bash
rdr exec HOST:19090 'command'
```

需要远端进程跨多轮 interaction 或 transport reconnect 保留 state 时，使用 stateful terminal：

```bash
rdr connect HOST:19090 --terminal-id debug
```

后续可通过：

```bash
rdr connect HOST:19090 --attach debug
```

重新 attach 同一个远端 PTY/process。

无需为 GDB、perf 或其他具体程序建立 RDR 专用 Skill/API；Agent 可以在需要时从 CLI help 发现 terminal 能力，再直接使用原生 Linux 工具。

## 7. Stateful Terminal

Runtime-owned PTY 的核心语义是：

> terminal/process lifetime belongs to the RDR runtime; TCP connections attach to it.

也就是：

```text
Agent connection A ----\
                       > terminal debug --> gdb / shell / REPL
Human connection B ----/
```

连接断开只 detach 当前 attachment，不 terminate 远端 process。

### 7.1 创建 / attach

```bash
rdr connect HOST:19090 --terminal-id core-debug
rdr connect HOST:19090 --attach core-debug
```

远端 process state 由原进程保存，例如 GDB 当前 thread/frame、shell variable、Python REPL state。

### 7.2 多 attachment

默认最多 2 个 connection 同时 attach：

- output 广播给所有 active attachment
- 每个 attachment 都可输入
- 输入按 frame 串行写入同一个 PTY
- `terminal.close()` 是全局结束，terminate terminal/process，对所有 attachment 生效
- 需要独占控制时把 server attachment limit 配成 1

V1 没有 per-terminal ACL；server token 集合是当前信任边界。

### 7.3 Detach / reconnect / replay

当 attachment 数变成 0，terminal 进入 detached 状态，但 process 继续运行。

此时 RDR 为该 terminal 保留最多 **4 MiB** output。第一个重新 attach 的 connection 会先收到 retained output，再接收 live output。

如果 detached output 超过 4 MiB，最旧内容被丢弃，client 会暴露 replay truncated 状态。

如果始终还有另一个 attachment 在线，则 terminal 从未进入 0-attachment 状态；V1 不为离线 viewer 保存 per-attachment catch-up cursor。

### 7.4 生命周期

```text
transport/client disconnect  -> detach current attachment, process survives
terminal.detach()             -> detach current attachment, process survives
terminal.close()              -> terminate terminal/process
remote process exits          -> terminal ends
token revoke                  -> terminate active/detached terminal
rdr server stop/shutdown      -> terminate all terminals
RDR server process restart    -> V1 cannot restore prior terminals
```

因此当前支持 **transport reconnect**，但不支持 **跨 RDR server process restart 的 session persistence**。

## 8. Stateless Operations

以下调用仍是 connection-scoped、一次性语义：

```bash
rdr identity HOST:19090
rdr exec HOST:19090 'uname -a'
rdr get HOST:19090:/remote/path ./local
rdr put ./local HOST:19090:/remote/path
```

`exec` 的 transport 断开会结束该 connection 所拥有的 command。需要长生命周期、需要跨 reconnect 保持 process state 的工作，应放入 stateful terminal，而不是为具体工具增加专用 API。

## 9. Perf

Perf 是 RDR 的通用 Linux-tool 场景。

一次性采样优先使用 stateless exec：

```bash
rdr exec HOST:19090 "pidstat -tid -p PID 1 5"
rdr exec HOST:19090 "perf stat -p PID -- sleep 10"
rdr exec HOST:19090 \
  "perf record -F 99 -g -p PID -o /tmp/rdr-perf.data -- sleep 20"
rdr exec HOST:19090 \
  "perf report -i /tmp/rdr-perf.data --stdio --percent-limit 0.5"
```

需要持续交互的 `perf top` / interactive `perf report` 可以直接运行在 stateful terminal 中。

大文件尽量留在远端，只在确有需要时下载：

```bash
rdr get HOST:19090:/tmp/rdr-perf.data ./rdr-perf.data
```

## 10. Core Dump / GDB

Core 很大时优先留在远端。复杂交互可使用稳定 terminal：

```bash
rdr connect HOST:19090 --terminal-id core-debug
```

然后正常运行：

```bash
gdb /path/server /path/core
```

例如：

```text
(gdb) info threads
(gdb) thread 17
(gdb) bt full
(gdb) frame 8
(gdb) info locals
(gdb) p variable
```

如果 transport 中断，新 connection 重新认证后：

```bash
rdr connect HOST:19090 --attach core-debug
```

会回到同一个 GDB process/PTY，继续之前的 state。

Live `gdb -p PID` 会 ptrace-stop 目标进程。这是 GDB/Linux 行为，不是 RDR 可以消除的副作用；生产进程 attach 应按实际冻结窗口和变更流程执行。

## 11. OOM / cgroup / logs

这些也保持通用 Linux workflow：

```bash
rdr exec HOST:19090 "rg 'ERROR|timeout' /path/server.log | tail -200"
rdr exec HOST:19090 "cat /proc/PID/smaps_rollup"
rdr exec HOST:19090 "cat /sys/fs/cgroup/.../memory.events"
rdr exec HOST:19090 "journalctl -k | tail -200"
```

如果主服务 OOM 后 RDR 也消失，应修复部署 failure domain，而不是增加 RDR API。

## 12. File Transfer

### 12.1 Download

```bash
rdr get HOST:19090:/remote/file ./file
```

下载使用稳定 `.<name>.rdr-part`：

- 中断后重试会尝试从现有 part 继续
- resume 前 server hash 远端 `[0:offset]` prefix，client 与本地 part prefix 比较
- prefix 不一致、part 过长或旧 server 缺少安全 range metadata 时自动从 0 重下
- 新传输 range 独立计算 MD5
- 最终核对 assembled size
- 成功后 `fsync + atomic rename`
- 失败/中断时保留 `.rdr-part`，目标文件不会被半截内容覆盖

Resume 节省的是网络传输量；为了确认已有 part 与当前远端文件一致，server 仍需要读取/hash remote prefix。

### 12.2 Upload

```bash
rdr put ./local-file HOST:19090:/remote/file
```

Client 发送 size + full MD5；Server 写临时文件，任一 chunk 使接收字节数超过声明 size 时立即拒绝并清理该 upload；完整接收后继续校验 size/checksum、`fsync`，成功后才 atomic replace 目标路径。

Upload 当前不支持 resume，失败后重新执行完整 `rdr put`。

## 13. Access 运维

Token 轮换推荐先增加新 token，再切 client，最后删除旧 token：

```json
{
  "tokens": ["old-token", "new-token"]
}
```

删除一个实际生效的 token 会关闭 authenticated connections，并清理 active/detached stateful terminals。这是访问边界的一部分。

如果要拒绝所有认证，请确认：

```text
local.tokens = []
global.tokens = []
no startup RDR_TOKEN
```

单独把某一个来源改成 `tokens: []` 不足以覆盖其他来源。

## 14. Smoke Test

首次部署至少验证：

```bash
rdr identity HOST:19090
rdr exec HOST:19090 'uname -a; id; pwd'
rdr get HOST:19090:/etc/hostname ./remote-hostname
rdr put ./inspect.py HOST:19090:/tmp/inspect.py
rdr connect HOST:19090
```

Stateful 能力需要验证时：

```bash
rdr connect HOST:19090 --terminal-id smoke-session
# 在远端设置可观察 state，然后断开 transport
rdr connect HOST:19090 --attach smoke-session
```

完整 package/test gate：

```bash
bash rdr/build.sh
```

## 15. 故障速查

| 现象 | 先查 |
|---|---|
| connection refused | server process / listener / 网络可达性 |
| server token not configured | effective token 三个来源是否全部为空 |
| invalid token | client 实际 token 是否在 server effective token 集合中 |
| terminal attachment limit reached | 当前 attachment 数；必要时调 `RDR_TERMINAL_MAX_ATTACHMENTS` 后重启 |
| unknown terminal | process 已退出、被 close、token revoke/server shutdown 清理，或 server 已重启 |
| replay truncated | 0 attachment 期间 output 超过 4 MiB |
| 看不到目标 PID/core/cgroup | namespace / mount / runtime visibility |
| perf/gdb Permission denied | uid / capability / ptrace / perf policy |
| 主服务 OOM 后 RDR 也消失 | failure domain 未隔离 |
| get 从 0 开始 | prefix 不匹配、part 过长或 server 不支持安全 range |
| put checksum/size mismatch | 临时文件不会 commit；修复后重试完整 upload |

## 16. 当前边界

RDR 1.0 提供 Runtime-owned process/PTY、独立 output cursor、terminal discovery、原生文件操作、MCP adapter 和自托管 Gateway/Relay。无法直连的环境参照 [Remote Gateway](README.md#remote-gateway-optional) 配置 TLS、设备认证和外部 OIDC Provider。原生 TCP 直连仍需可信网络。

当前不提供：

- 跨 RDR server process restart 的进程/terminal/session persistence
- 超出有界内存历史的持久化 output spool
- per-terminal / per-process ACL
- Gateway Registry 之外的 fleet management 平台
- parallel multi-connection download
- resumable upload
- perf/log/core/OOM 专用 API

这些能力只有在真实使用 Evidence 证明存在稳定需求时再增加。当前验收标准仍是 Local Parity：与直接进入目标运行环境相比，Agent/工程师不应因为远程边界失去主要调查能力。

## 17. Account Gateway 与设备配对

RDR 1.1 的 Account Gateway 使用 IdP 签发的 API access token。Gateway 以 token 中经过验证的 `iss` 和 `sub` 标识 owner，并要求对应的 API scope。

### 配置 Auth0

1. 创建 custom API。设置 API identifier，选择 RS256 和 **RFC 9068** access token profile。启用 RBAC，并将 `rdr:connect` 和 `rdr:enroll` 授予需要对应权限的用户。若要使用 refresh token，启用 API 的 Allow Offline Access。
2. 创建 Native application。将 Token Endpoint Authentication Method 设为 None，并启用 Device Code grant。若要使用 refresh token，同时启用 Refresh Token grant。为该应用启用 Google social connection。Device Code flow 不支持使用 Auth0 developer keys 的 social connection，除非租户使用 Universal Login。为 Google connection 配置自己的 Google OAuth client。RDR CLI 使用 public client ID。
3. 在 IdP 管理端确认获准账号的稳定 subject。将每个 subject 作为 `--account-subject` 交给 Gateway。Gateway 使用 `--oidc-issuer` 配置的同一 issuer，保留 URL 原有的尾部斜杠。

[Auth0 device authorization](https://auth0.com/blog/device-authorization-flow-rust-cli-axum-api/) ·
[Auth0 access token profiles](https://auth0.com/blog/jwt-access-tokens-profiles-now-in-ga/) ·
[Google social connection](https://developer.auth0.com/resources/labs/authentication/google-social-connection-to-login)

### 在隔离环境验证

为 staging 使用单独的 registry、端口、证书和测试设备。以下环境变量由部署者配置。它们保存公开的 issuer、audience、client ID、已验证 subject 和本地文件路径。

```bash
rdr-gateway serve --registry "$STAGING_REGISTRY" \
  --agent-listen 0.0.0.0:17443 --tls-cert "$RELAY_CERT" --tls-key "$RELAY_KEY" \
  --http-listen 0.0.0.0:18443 --http-tls-cert "$GATEWAY_CERT" --http-tls-key "$GATEWAY_KEY" \
  --public-url "$GATEWAY_URL/mcp" \
  --oidc-issuer "$ISSUER" --audience "$API_AUDIENCE" \
  --account-client-id "$PUBLIC_CLIENT_ID" \
  --account-subject "$VERIFIED_SUBJECT_A" --account-subject "$VERIFIED_SUBJECT_B"
```

在设备或 Agent 端安装 `rdr-runtime[mcp]`。由用户在浏览器中打开 CLI 提示的 verification URI，输入 user code 并同意。Auth0 需要 `--audience`。Keycloak fixture 使用 audience mapper，CLI 省略 `--audience`。

```bash
rdr account login --gateway "$GATEWAY_URL" --issuer "$ISSUER" \
  --client-id "$PUBLIC_CLIENT_ID" --audience "$API_AUDIENCE"
rdr account status
```

如果 staging 使用私有 CA，给 `login` 提供 `--ca`。该选项也适用于后续 MCP 请求。`pair` 的 `--ca` 校验 Relay listener 的证书。

在设备上运行 `pair`。该命令使用本机的 Runtime access config，并在前台运行 Relay。按本机实际 Runtime 地址设置 `--runtime`。

```bash
rdr account pair --device "$DEVICE_ID" --gateway "$RELAY_HOST:17443" \
  --runtime 127.0.0.1:19090 --access-config /etc/rdr/access.json --yes
```

CLI 默认将 Relay token 写入 `~/.config/rdr/relay/<id>.token`。设置了 `XDG_CONFIG_HOME` 时，CLI 使用该目录。也可以用 `--device-token-file` 指向已有的用户私有目录。记下 CLI 显示的路径。重启设备后，使用 `rdr-relay --device-token-file` 和同一组 Relay 参数启动。Relay 之后使用独立的 Relay token 自动重连。

在 Agent 端用同一账号执行 `login`，然后检查设备：

```bash
rdr account list
rdr account doctor "$DEVICE_ID"
rdr account call list_processes --arguments "{\"device\":\"$DEVICE_ID\"}"
```

Python Agent 可通过 `rdr.account.Account().mcp()` 获得经过认证的 MCP SDK session。`--profile` 可指定不同的本地账号 profile。CLI 优先使用可用的系统 credential store。该路径需要当前 Python 环境已安装 `keyring`，并可访问 macOS Keychain 或 Linux Secret Service。文件保存路径使用仅当前用户可访问的目录和 `0600` 文件。CLI 在 access token 到期前尝试 refresh。`rdr account logout` 删除本机账号凭据。IdP 管理员可另行撤销 refresh token。

### 接入 ChatGPT 自定义 MCP

ChatGPT 使用 Authorization Code + PKCE，作为第二个 client 访问同一个 Account Gateway。设备 owner 仍按 `iss` + `sub` 绑定，与签发 token 的 client 无关。

1. Auth0 API 的 JSON Web Token (JWT) Profile 必须是 RFC 9068。`Auth0` profile 的 header 为 `typ=JWT`，并用 `azp` 表示 client。Account Gateway 拒绝这种 token。
2. API identifier 必须与 `--public-url` 完全相同，例如 `https://rdr.example.com/mcp`。Gateway 的 `--audience` 和 CLI 的 `--audience` 都使用这个值。ChatGPT 把 protected-resource metadata 中的 `resource` 原样作为 `resource` 参数发送。租户启用 Resource Parameter Compatibility Profile 后，Auth0 用该参数确定 token audience。已有 API 的 identifier 不能修改；不一致时新建 API，并配置相同的 scope 和 RBAC。owner 绑定不包含 audience，换 API 不影响已绑定设备。
3. 创建 Regular Web Application。启用 Authorization Code grant；需要 refresh 时再启用 Refresh Token grant。Allowed Callback URLs 原样填写 ChatGPT 连接设置中显示的 redirect URI。为它启用与 CLI 应用相同的 connection，使同一个人获得同一个 `sub`。
4. Gateway 再追加一个 `--account-client-id "$CHATGPT_CLIENT_ID"`。staging 脚本中写成 `ACCOUNT_CLIENT_ID=("$PUBLIC_CLIENT_ID" "$CHATGPT_CLIENT_ID")`。
5. 在 ChatGPT 中添加 connector。URL 填 `--public-url`，OAuth 使用用户自定义 client，填入该应用的 client ID 和 secret。未认证请求返回 401，`WWW-Authenticate` 的 `resource_metadata` 指向 `/.well-known/oauth-protected-resource/mcp`。该文档列出 issuer 和 `rdr:connect`。

ChatGPT 只能访问公网 HTTPS 地址，证书必须匹配所访问的主机名。按“切换与回退”配置公网入口，不改动既有 `443` 服务。

[Auth0 access token profiles](https://auth0.com/docs/secure/tokens/access-tokens/access-token-profiles) ·
[Auth0 resource parameter compatibility profile](https://auth0.com/ai/docs/mcp/guides/resource-param-compatibility-profile) ·
[ChatGPT MCP authentication](https://developers.openai.com/apps-sdk/build/auth)

### 连接诊断

Gateway journal 的 `gateway.http` 每个 MCP HTTP 请求记录一行：`request_id`、method、path、status、
受限 JSON-RPC method（`tools/call:<name>`）、`rpc_state`（`body` / `unknown` / `empty`）、
`tools/list` 的 `tools_count`、耗时和 user agent；不记录 header、body、参数或结果。method 在
认证中间件之前从有界请求前缀读取，所以提前返回 401 的请求仍会记录实际尝试的 method。

`gateway.token_rejected` 只记录固定、非 secret 的事实：异常类名、封顶的 segment 数、固定
header 类别（`jwt`/`at+jwt`/`other`、允许的 algorithm 或 `other`）、claim 存在性，以及
issuer / audience / client / subject allowlist 的布尔结果；不记录 token、subject、client ID、
header/claim 值或库异常原文。诊断是 best-effort，永不改变认证结论。`gateway.device_denied`
记录 server 侧原因（`scope`、`owner`、`revoked`、`unknown`、`account_required`、`device_scope`）。

这些日志只用于区分：请求未到达、401、`initialize` 后没有 `tools/list`、`tools/list` 返回空数组、
非空数组但客户端未导入。它们不证明根因；真实 ChatGPT 请求出现后才能判断。缺少
`securitySchemes` 或 metadata 改造本身不等于修复成功。未认证 discovery 正常、但 journal 只有
`DecodeError` 时，优先核对 API identifier 是否与 `--public-url` 完全一致，以及租户是否启用了
Resource Parameter Compatibility Profile。

### 登记、撤销和迁移

- `rdr:connect` 允许通过 MCP 使用自己尚未撤销的设备。`rdr:enroll` 允许登记和撤销自己的设备。Gateway 在账号模式下只接受 `--account-client-id` 列出的 client 和 allowlist 中的 subject。
- 如果登记响应丢失或 Relay token 写入失败，先用 `rdr account revoke "$DEVICE_ID" --yes` 撤销该 ID，再用新 ID 配对。Gateway 为已撤销设备保留 ID。
- 撤销后 Gateway 关闭 Relay 控制和数据连接，并拒绝重连。设备 Runtime 继续运行，已启动的进程仍由设备 Runtime 管理。移除账号授权需要将该 subject 从 Gateway 启动参数移除并重启账号 Gateway。
- 对已有设备，管理员先确认 IdP subject，再以运行 Gateway 的系统用户执行 `rdr-gateway device --registry "$REGISTRY" bind-owner "$DEVICE_ID" --issuer "$ISSUER" --subject "$VERIFIED_SUBJECT"`。绑定保留 Relay token，并让现有 Relay 重新连接。
- 未绑定设备仍可在 legacy Gateway 使用 `rdr:device:<id>` 或 `rdr:device:*` 访问。绑定后，RDR 1.1 仅通过 Account Gateway 向设备 owner 开放 MCP。不要让运行 RDR 1.0 的 Gateway 同时读取账号 registry。

### 可复现 staging 入口

使用 [`scripts/account-staging.sh`](scripts/account-staging.sh) 在一个独立版本目录中安装 account Gateway。脚本不修改现有服务，只创建独立 systemd unit、registry、venv 和 loopback listener。配置文件保持在 repo 之外（`0600`），只包含路径和公开标识，不包含 token 或私钥。

```bash
cp scripts/account-staging.env.example /secure/account-staging.env
chmod 600 /secure/account-staging.env
# 按实际主机、端口、证书、issuer/audience/client/subject 编辑

bash scripts/account-staging.sh preflight /secure/account-staging.env
bash scripts/account-staging.sh stage /secure/account-staging.env
bash scripts/account-staging.sh status /secure/account-staging.env
```

- `preflight` 检查远端 root、Python 3.10+、systemd/openssl/curl、端口空闲、磁盘空间和本地 wheel SHA-256。
- `stage` 把 wheel 复制到 `ARTIFACT_DIR/VERSION`，创建版本化 venv，安装 `[mcp]` 或 `EXTRAS`，初始化独立 registry，安装独立 systemd unit，并只绑定 loopback。启动后脚本要求未认证请求返回 `401`，并验证 Relay 与 MCP 两张 TLS 证书。
- `status` 只读报告 unit、listener、未认证请求状态和 registry 设备数量。
- 测试设备的隔离 Runtime 继续使用 `rdr server start/status/stop`（`rdr/deploy.py`）管理；Gateway 使用已有的 `rdr-gateway serve` 和 systemd unit，不引入新的控制平面。
- `rollback` 只管理 staging Gateway；先停止测试设备的隔离 Runtime（`rdr server stop`）。`PURGE=1` 还删除版本化 venv、config、registry 和 log。`ARTIFACT_DIR` 中的 wheel 保留，便于重新部署。
- `stage` 不做原地升级：同一 `VERSION` 的 venv 已存在或 staging 端口被占用时会拒绝。先 `rollback`，或用新的 `VERSION` 目录重新 stage。
- 若已有 Gateway 使用固定端口，staging 不得复用这些端口或改动其 unit/registry。测试通过已认证 SSH forwarding 访问 loopback MCP；不要把 staging listener 暴露到公网。

### 身份提供方验证

staging 可以使用真实 IdP fixture，也可以使用 loopback signed test issuer。使用 signed test issuer 时，它只验证协议、配对、owner 隔离和重连路径，**不是 Google/Auth0 验证**；必须在 evidence 中明确标记。

真实 Google/Auth0 验证仍需要：tenant/API/app 配置、允许的 Google social connection、公开 client ID、API audience、至少两个已验证 subject。缺少这些条件时保留 legacy live 部署，不切换账号路径。

### 切换与回退

1. 保持现有 live Gateway/Relay 端口、unit、registry 和凭据不变，先用独立 staging 端口与测试设备验证。
2. 由 owner 配置公开 Relay/MCP DNS 记录，并为 Relay 与 HTTPS MCP 签发匹配证书。不要改动其他 DNS 记录或既有 `443` 反向代理。
3. 公开入口只转发经过认证的 HTTPS Gateway。不要让 legacy no-auth MCP 或 staging listener 暴露到公网。
4. 在 staging 验证真实 IdP 登录、两个 owner 的隔离、未知账号拒绝、撤销和重连。获得明确批准后，再备份现有 registry 和服务配置，并为已确认身份的设备绑定 owner。
5. 回退时先停止账号 Gateway，再恢复原服务配置及 legacy registry。恢复前核对备份后的撤销记录，避免重新启用已撤销的设备。账号模式新登记的设备留在账号 registry。

### 已运行 account Gateway 的版本升级

对于已完成账号迁移的 Linux systemd 服务，使用 [account-gateway-release.sh](scripts/account-gateway-release.sh)。
该脚本接管原先手工维护的 production wheel 部署、预检和回退步骤；不创建新的 Gateway 服务，也不修改 registry、认证、TLS 或设备 Runtime/Relay。

在 Gateway 主机上使用 root 执行。COMMIT 和 SHA256 来自已验证的联合发布 manifest：

```bash
bash scripts/account-gateway-release.sh stage "$WHEEL" "$SHA256" "$COMMIT"
bash scripts/account-gateway-release.sh preflight "$COMMIT"
bash scripts/account-gateway-release.sh activate "$COMMIT" "$CURRENT_VENV_BASENAME" "$HTTPS_MCP_URL"
# 回退到本次切换前的 unit 配置（保留两个版本的 wheel 和 venv）
bash scripts/account-gateway-release.sh rollback "$COMMIT" "$HTTPS_MCP_URL"
```

- 新 venv 仅安装代码依赖时使用 022 umask；凭据及 registry 权限不变。
- stage 和 activate 必须使用 systemd 的实际 User/Group 完成 Python import 及 CLI 入口检查；预检失败不切换生产。
- activate 校验当前版本、候选 wheel SHA-256，并保存原 unit。只改 ExecStart 的 venv 路径，原子替换 unit；启动或 HTTPS 未认证 401 检查失败自动恢复。
- 401 是认证入口健康检查，不能代替已认证 MCP、设备 Ready、执行及 Agent 交互验收。切换后的设备状态仍需独立核验。
- 有 drop-in 或非标准 ExecStart 时脚本拒绝自动修改。备份已存在时先核对前次切换结果，不覆盖回退依据。保留原 venv，避免原地升级。
- staging 也使用实际服务用户预检。正常的 Python 环境安装权限不应传播到私有配置。

## Herdr Tools 共享发布（可选）

Agent 专用 MCP 工具在选定设备上调用共享 CLI；RDR Core 不依赖 Node 或 Herdr。采用[联合发布](../scripts/README.md)中的同一个 Herdr Tools tarball。设备安装后，通过目标服务环境 `RDR_HERDR_TOOLS` 指定已验证 CLI 的绝对路径，或将其加入 PATH。未安装共享 CLI 的设备仍保留原有 RDR 通用能力。
