# RDR First / RDC Fallback — 证据记录

对应计划：[`rdr-first-delivery-plan.md`](rdr-first-delivery-plan.md)。本文件只记录实际运行
过什么、在哪个 artifact 上运行、看到了什么。私有主机名、账号、client ID、subject、token
和部署路径不进入本文件；原始输出保存在任务私有目录。

## 2026-12-11 接手基线

| 检查 | 命令 / artifact | 结果 |
|---|---|---|
| 工作树 | `origin/main` `5e9c1d5`，独立 worktree | clean |
| RDR 开发 suite | `cd rdr && PYTHONPATH=src python3 -m pytest -q`（Python 3.10.12） | 127 passed, 23 skipped |
| 跳过原因 | 未安装可选 `mcp` 依赖 | MCP / gateway 测试按设计跳过 |
| 公网未认证 MCP | `POST $PUBLIC_URL/mcp` | `401`，`WWW-Authenticate` 带 `resource_metadata` |
| RFC 9728 文档 | `GET $PUBLIC_URL/.well-known/oauth-protected-resource/mcp` | `resource` 与 `$PUBLIC_URL` 一致；`authorization_servers` 为配置的 Auth0 issuer；`scopes_supported=["rdr:connect"]` |
| 生产 Gateway unit | systemd `active/running` | MCP loopback HTTPS；Relay 公网 TLS；未认证请求 401 |
| 生产 registry | 只读统计 | 3 台设备，均有 owner，未撤销 |
| 设备在线 | Gateway journal | 3 台设备 `gateway.device_online`；无 `device_offline` |
| Token 拒绝 | Gateway journal | 切换后出现 `gateway.token_rejected`，`reason=DecodeError` |
| Auth0 client 探测 | `/authorize`（错误 redirect URI） | 返回 callback URL mismatch，说明 client 存在；不是 unknown client |
| Auth0 device grant 探测 | `/oauth/device/code` | `unauthorized_client`；未知 client 返回同样错误，不能据此判断 app 类型 |
| host-A | SSH 只读 | Debian 12；旧版 `rdr`；无运行中 Runtime；无 account CLI |
| host-B | SSH 只读 | Gateway 主机；无 Runtime；account registry 无 host-A/host-B |

### 解释与边界

- `DecodeError` 发生在 JWT 解码/验签阶段。现有日志没有记录 token 形状，因此无法区分
  opaque token、audience 不匹配、issuer 不匹配或非 JWT bearer。T1.1 增加非 secret 形状
  诊断后再判断。
- 未认证 discovery 正常，不代表 ChatGPT 已能加载工具。`tools/list` 需要有效 bearer；
  在 T1.2/T1.3 完成前，ChatGPT 真实客户端验收保持 `blocked`。
- 生产只读检查没有修改 unit、registry、证书、设备绑定或入口。

## 已有验收记录对照

| 能力 | 已有证据 | 本次是否重做 |
|---|---|---|
| Runtime exec / PTY / 文件 / 搜索 / 断连恢复 | `rdc-parity-results.md` T1、`agent-native-results.md` | 否；只在真实设备 workflow 上复验 |
| MCP stdio 工具面 | `rdc-parity-results.md` T2、`tests/test_mcp.py` | 否；新增诊断用例 |
| Gateway / Relay / OIDC / owner 隔离 / 撤销 / 重连 | `rdc-parity-results.md` T3、`account-pairing-results.md`、`account-staging-results.md` | 否；只补真实 ChatGPT 客户端与生产只读核对 |
| 真实 hc fixture | `tests/test_mcp.py::test_real_hc_fixture`（opt-in） | 否；用于 workflow A 的本地基线 |
| Agent workflow（搜索/编辑/进程/PTY/重连） | `tests/agent_scenario.py` | 否；映射到 workflow A/B |

## 待填

- T1.1 token 拒绝诊断的测试与生产观测。
- T2.x 真实 PNG/JPEG 的 ImageContent 证据。
- T3.x host-A 隔离 Runtime / relay / 配对证据；host-B 拓扑决策。
- A–E 真实 workflow 的调用次数、耗时、失败类别。
- T4–T6 的策略、恢复窗口复现与账号诊断证据。

## 2026-12-11 P0-0：工具注册为 0

用户确认 ChatGPT 插件详情为 0 个已发现接口，不是模型不选择工具。按 OpenAI 官方
`connect-chatgpt` / `build/auth` / `reference` 核对后，先做最小兼容与可观测性，不开放
任何执行、文件、设备数据，也不移除 JWT/owner 鉴权。

缺少 `securitySchemes` 或 metadata 改造本身不是已证实的根因；本 PR 不宣称修复成功。
真实 ChatGPT 请求出现后才能定根因。

| 检查 / 变更 | 证据 | 结果 |
|---|---|---|
| 每个工具带 `_meta.securitySchemes=[{"type":"oauth2","scopes":["rdr:connect"]}]` | `tests/test_account.py::test_tool_metadata_and_access_log` | pass；stdio adapter 不声明 OAuth；不作为根因修复声明 |
| 工具注解 `readOnlyHint`/`destructiveHint`/`openWorldHint` | 同上、`tests/test_mcp.py::test_tool_metadata_for_direct_adapter` | pass；读工具只读，命令/PTY 输入 open-world + destructive |
| `gateway.http`：认证前有界读取 method；request_id/status/rpc/rpc_state/UA/elapsed；无 header/body/params/result | `test_tool_metadata_and_access_log`、`test_unauthenticated_request_still_logs_rpc_method` | pass；无 token 的 `initialize` 请求返回 401 仍记录 `rpc=["initialize"]`、`rpc_state="body"` |
| `tools/list` 实际数量与请求关联 | `test_tool_metadata_and_access_log` | pass；`gateway.http` 的 `tools_count == len(listed)`，按 `request_id` 关联；空数组 vs 非空可区分 |
| token 拒绝诊断：固定 reason、封顶 segment、固定 header 类别、claim 存在性、allowlist 布尔；无库异常原文/header/claim 值 | `tests/test_account.py::test_rejected_token_diagnostics_are_non_secret` | pass；opaque、native profile、wrong audience、other client、非字符串 client_id/sub 均 401 |
| 诊断不影响认证结论 | 同上 | pass；非字符串 claim fail closed，不出现 500；`_shape` 异常被吞掉并标记 `shape_error` |
| 纯 OAuth 决策 | 本文件与计划 T0.4 | 保持服务端 JWT；未实现混合 OAuth |
| 全量回归 | core: `PYTHONPATH=src python3 -m pytest -q`；mcp: `PYTHONPATH=src python3 -m pytest -q --ignore=tests/test_conpty_contract.py` | core 127 passed / 27 skipped；mcp 145 passed / 7 skipped |

尚未完成（真实客户端）：

- 用受授权 token 对生产执行 `initialize` + `tools/list` + `list_devices`。当前没有可用的
  真实 access token；模拟 JWT 不作为验收。
- ChatGPT 插件详情非零工具与成功调用。需要用户按 Refresh 流程操作。
- 生产 `gateway.http` 观测：待部署后确认 ChatGPT 是否到达 `tools/list` 以及 status。

本轮可部署 artifact（未部署，需批准）：

| 项目 | 值 |
|---|---|
| 部署 commit | `620c7a5d0eadca6e761e5a4152d1f1de60692357` |
| wheel | `rdr/dist/rdr_runtime-1.1.0rc2-py3-none-any.whl` |
| wheel SHA-256 | `02554335460b596a9634963ccde55cba995a47ac36c70a2e24e47a6eda31acfd` |
| sdist SHA-256 | `79f3c4d2f6673b436700a51b0aaffc1597665659bce86a975043bc8c634e0ad7` |
| `build.sh` | rc=0；core wheel venv 125 passed / 27 skipped；`wheel[mcp]` 146 passed / 6 skipped；`version: 1.1.0rc2` |
| wheel 源文件核对 | 25/25 个 `rdr/*.py` 与 commit `620c7a5d0eadca6e761e5a4152d1f1de60692357` 逐字节一致；无缺失/多余；无 tests；METADATA version 1.1.0rc2 |
| 工具数 | 34（21 同名 + 13 RDR 专有；本 P0-0 commit 不新增工具；`get_account`/`read_image` 在后续分支） |
| 工具元数据快照 | 34/34 带 `_meta.securitySchemes=[{"type":"oauth2","scopes":["rdr:connect"]}]` 与 annotations |

### rc3 Host 修复 artifact（待 controller 部署）

| 项目 | 值 |
|---|---|
| 部署 commit | `4aadf59d6b3a286533fd1d6e0e9dd2a9e402174a` |
| wheel | `rdr/dist/rdr_runtime-1.1.0rc3-py3-none-any.whl` |
| wheel SHA-256 | `ede186dde253c5f9580af5e34e5fbd45d6c47bf8e1bf3e2de59cd0b86f99fc85` |
| sdist SHA-256 | `6a76a0cf058c5aa1526a610bffcd20dcb659da5531b2d76639000e36e3b74180` |
| `build.sh` | rc=0；core wheel venv 125 passed / 29 skipped；`wheel[mcp]` 148 passed / 6 skipped；`version: 1.1.0rc3` |
| wheel 源文件核对 | 25/25 个 `rdr/*.py` 与 commit `4aadf59` 逐字节一致；无缺失/多余；无 tests；METADATA version 1.1.0rc3 |

部署命令（controller 在 Gateway 主机执行；路径按现有部署替换）：

```bash
install -d -m 0755 /opt/rdr-account-gateway/artifacts/1.1.0rc3
cp rdr_runtime-1.1.0rc3-py3-none-any.whl /opt/rdr-account-gateway/artifacts/1.1.0rc3/
python3 -m venv /opt/rdr-account-gateway/venv-1.1.0rc3
/opt/rdr-account-gateway/venv-1.1.0rc3/bin/pip install \
  '/opt/rdr-account-gateway/artifacts/1.1.0rc3/rdr_runtime-1.1.0rc3-py3-none-any.whl[mcp]'
cp /etc/systemd/system/rdr-account-gateway.service /var/backups/rdr-auth0/rdr-account-gateway.before-rc3.service
sed -i 's#venv-1.1.0rc2#venv-1.1.0rc3#' /etc/systemd/system/rdr-account-gateway.service
systemctl daemon-reload && systemctl restart rdr-account-gateway.service
systemctl is-active rdr-account-gateway.service
journalctl -u rdr-account-gateway.service -n 30 --no-pager
curl -sS -o /dev/null -w '%{http_code}\n' -X POST "https://$PUBLIC_HOST/mcp" \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  --data '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}'
```

回滚：把 unit 的 `venv-1.1.0rc3` 改回 `venv-1.1.0rc2`，`systemctl daemon-reload && systemctl restart
rdr-account-gateway.service`。registry、证书、设备绑定、Auth0/owner 均不改。

部署风险 / 回滚：

- 生产操作由 controller 审核后执行；本分支未部署。
- 风险：Gateway 重启期间 MCP 请求短暂不可用；设备 Relay 自动重连，registry 不变；只新增日志与
  工具 metadata，JWT/owner/scope 鉴权逻辑不变。AccessLog 只对 `POST /mcp` 做最多 64 KiB / 1 s
  的认证前有界读取，其余请求直接透传；不记录 token、header、参数或结果正文。
- 回滚：恢复原 unit 的 rc1 `ExecStart` 并重启；registry、证书、设备绑定、client ID/subject
  allowlist 均未改动，无需数据迁移。

最短刷新步骤（部署/重启后）：

1. ChatGPT → Plugins/Connectors → RDR 连接 → **Refresh**（官方 `connect-chatgpt` 的更新流程）。
2. 若无 Refresh 或列表仍为 0：删除并重新添加 connector（清除空工具列表缓存；可能需要重新
   OAuth 同意）。不要先改 Auth0 或协议。
3. 新建会话（旧会话会缓存工具列表），打开插件详情确认真实工具数非零。
4. 若仍为 0：查 Gateway journal 的 `gateway.http`：
   - 没有 `initialize`/`tools/list` 请求 → 客户端未发起，继续检查连接/缓存。
   - 有请求但 status=401，且伴随 `gateway.token_rejected` → 按 `reason`/`segments`/`aud_matches`/
     `client_id_allowed` 判断 Auth0 API profile/audience 或 client allowlist。
   - status=200 但 ChatGPT 仍 0 → 继续核对 `securitySchemes`/annotations/客户端版本。

## 2026-12-11 生产部署回执（controller）

controller 已把 commit `620c7a5d0eadca6e761e5a4152d1f1de60692357` 对应、wheel SHA-256
`02554335460b596a9634963ccde55cba995a47ac36c70a2e24e47a6eda31acfd` 的 rc2 安装并切换到
生产 Gateway。以下为脱敏证据：

| 检查 | 结果 |
|---|---|
| 部署 | rc2 wheel installed/switched；旧运行环境和 unit backup 保留 |
| Relay | 3/3 `online/ready` |
| public PRM | 200 |
| 未认证 `initialize` | 401；`gateway.http` 记录 `rpc=["initialize"]`, `status=401` |
| registry | 内容不变 |
| Auth0 / owner | 未改；ChatGPT Primary 连接和 `rdr:connect` 仍存在 |
| ChatGPT 工具 | 本会话仍无 RDR 工具；升级后日志只有 controller probe 与无关爬虫请求，尚无真实 ChatGPT `initialize`/`tools/list` |
| 浏览器刷新 | existing-profile grant 缺失，无法由浏览器控制执行；等待用户触发一次实际 Refresh |
| 真实 E2E | 未验收；根因未定，不宣称修复成功 |

这条回执证明新的认证前 method peek 在生产可用：未认证 `initialize` 在 401 时仍被记录。它不证明
ChatGPT 会重新发现工具；需要用户实际 Refresh 后看 `tools_list` 的 `tools_count`。

## 2026-12-11 16:45–16:50 UTC 生产 journal 复核

- 只有 controller 的 PRM `GET` 200 和 `initialize` `POST` 401 两条 MCP 相关探针；没有真实
  ChatGPT `initialize`/`tools/list`。
- 三台设备仍 `Ready`；ChatGPT 当前会话仍 0 tools。
- 这不能作为 Auth0 或 schema 根因证据；只说明 ChatGPT 没有把请求发到 Gateway（或请求未离开
  ChatGPT 客户端）。

## offline_access 证据（候选原因，未证明）

- Auth0 discovery 现在列出 `offline_access`（controller 刚启用 Allow Offline Access）。
- 生产 PRM 的 `scopes_supported` 仍只有 `rdr:connect`。
- ChatGPT 已记录的授权是 `openid` / `email` / `rdr:connect`，没有 `offline_access`；这发生在
  Allow Offline Access 打开之前。
- 官方 Help Center：没有 `offline_access` 时，ChatGPT 可能在原始授权过期后失去访问；provider
  的 discovery metadata 变化后，需要 **recreate the app** 让 ChatGPT 重新拉取 metadata。
- 这是候选解释，不是根因结论。必须先用真实 Auth0 token 证明 Gateway 的 `tools/list` 和
  `list_devices`。

## 真实 OAuth 探测路径（最小可执行动作）

脚本：[`oauth_probe.py`](oauth_probe.py)。它使用现有 ChatGPT Regular Web App 的 client ID/secret
（secret 由使用者本地 getpass 输入，不经过本会话），走正式 Authorization Code + PKCE，调用
`initialize` -> `tools/list` -> `list_devices`，可选 refresh-token 验证；只打印工具数、设备
`online/ready` 等非 secret 结果。

使用者需要的最小动作：

1. 在 Auth0 应用 Allowed Callback URLs 中加入 `http://127.0.0.1:8765/callback`。
2. 在能打开浏览器的机器上运行（secret 本地输入）：

```bash
python3 rdr/validation/oauth_probe.py \
  --gateway "$PUBLIC_MCP_URL" \
  --issuer "$AUTH0_ISSUER" \
  --client-id "$CHATGPT_CLIENT_ID" \
  --audience "$PUBLIC_MCP_URL" \
  --redirect-uri http://127.0.0.1:8765/callback \
  --scope 'openid email offline_access rdr:connect' \
  --check-refresh
```

预期证据：`tools_count: 34`、`devices_count: 3`、`refresh_token_received: true`、
`refresh_ok: true`。若 `tools_count` 非零，Gateway 纯 OAuth 路径被证明；若 401，按
`gateway.token_rejected` 的固定字段定位 token/Auth0 配置。若 `offline_access` 未出现在授权
结果，重新检查 Auth0 应用与 scope 请求。

Inspector 替代路径（官方 CLI 支持静态 client）：

```bash
npx @modelcontextprotocol/inspector --cli "$PUBLIC_MCP_URL" --transport http \
  --method tools/list \
  --client-id "$CHATGPT_CLIENT_ID" --client-secret "$CLIENT_SECRET" \
  --callback-url http://127.0.0.1:6276/oauth/callback
```

需要先把这个 callback 加入 Auth0；web UI 可显式设置 `openid email offline_access rdr:connect`。

## 真实 token 通过后的 ChatGPT 侧动作

如果 `oauth_probe.py` 证明 34 tools / 3 devices，则 Gateway 纯 OAuth 已证明，0 tools 是客户端
状态问题。官方 Help Center 说 Refresh 需要有效连接；provider metadata 变化后需要 recreate the
app 让 ChatGPT 拉取新 metadata。社区报告同一名称重新添加可能保留缓存；使用**新的 connector
名称、同一 URL**重新添加可强制新的工具快照和授权。之后确认插件详情非零工具，并调用
`@RDR list_devices`、`start_process`/`read_process_output`。这是用户/controller 动作；
不绕过浏览器 grant，不擅自改账户。

## mixed 对照端点的决策

现在不实现、不部署。只有拿到以下真实证据之一才做隔离对照：

- 真实 Auth0 token 对生产纯 OAuth 的 `initialize`/`tools/list` 成功（34 tools），但 ChatGPT
  仍不发送 `initialize`/`tools/list`；或
- ChatGPT connector 被配置为 mixed（“OAuth or no authentication”），且其未认证 discovery
  被当前纯 OAuth 401 阻断。

对照端点只公开静态工具描述（`initialize`/`tools/list` 无认证）；所有
`tools/call` 仍强制原 JWT/owner/scope，不暴露设备/文件/执行数据，不改现网纯 OAuth。需要批准。

## 2026-12-11 ChatGPT DNS 报错证据（BLOCKED）

用户侧 ChatGPT 报 DNS 解析失败，工具仍为 0。Controller 已核实：

| 检查 | 结果 |
|---|---|
| `$PUBLIC_HOST` 公共递归 DNS（Cloudflare/Google/Quad9） | NOERROR；A 指向当前 host-B；TTL 约 300s |
| `$PUBLIC_HOST` AAAA | NOERROR/NODATA |
| 两台 Cloudflare 权威 NS | 同样返回当前 A |
| device-B / 独立 VPS 的 HTTPS PRM | 200；TLS 校验成功 |
| 独立 VPS 到 Auth0 discovery | 200 |
| 生产 rc2 journal（至 16:52:23 UTC） | 仅 controller 的 PRM/initialize 探针；无真实 ChatGPT `initialize`/`tools/list` |

本机复核（2026-12-11）：

| URL / host | 结果 |
|---|---|
| `POST https://$PUBLIC_HOST/mcp`（无 token） | 401；`resource_metadata="https://$PUBLIC_HOST/.well-known/oauth-protected-resource/mcp"` |
| `/.well-known/oauth-protected-resource/mcp` | 200；`resource=https://$PUBLIC_HOST/mcp`；`authorization_servers=[Auth0 issuer]`；`scopes_supported=["rdr:connect"]` |
| `/.well-known/oauth-protected-resource`（根） | 404 |
| Auth0 `/.well-known/openid-configuration` | 200；issuer/authorize/token/jwks 都在 Auth0 host；`offline_access` 在 `scopes_supported` |
| Auth0 `/.well-known/oauth-authorization-server` | 200 |
| discovery 文档中的唯一 host | `$PUBLIC_HOST`、`$AUTH0_HOST`；两者 A/AAAA 均可解析（本机 1.1.1.1） |

结论：**当前不能归因于 host-B 的 A/AAAA、公共 DNS 或证书**。仍需 ChatGPT 报错中的**实际
hostname 和完整错误文本**；可能是 connector 内保存的旧 URL、ChatGPT 云端解析/负缓存，或
OAuth/discovery 中某个未被本机枚举到的 URL。未拿到该 hostname 前保持 **BLOCKED**，不改 DNS、
A/AAAA、TLS、Auth0 或生产入口。

需要的唯一用户输入（不要求再次刷新）：ChatGPT 弹窗/日志的完整 DNS 错误文本，以及其中出现的
hostname；如果插件设置里能看到 server URL，请一并给出该 URL。

候选下一步（按 hostname 分流，不是现在盲改）：

- hostname 是 `$PUBLIC_HOST`：核对 ChatGPT 云端解析/负缓存；确认 connector URL 是
  `https://$PUBLIC_HOST/mcp`；必要时等 TTL 过期或换新 connector 名称（不改 DNS）。
- hostname 是 Auth0：核对租户/Cloudflare/企业网络；本机与 VPS 均 200。
- hostname 是其他旧域名：更新 connector 的 server URL；不改现网。
- 若证据显示 ChatGPT 先请求根 PRM 且 404：再评估是否增加根 PRM 别名；当前无证据。

## 2026-12-11 ChatGPT 插件身份查询复核

- 按名称 `RDR` 查询：found；与已安装 `plugin_asdk_app_…` ID 查询返回完全相同的 Primary
  `link_id`、`openid email rdr:connect`、Allow all actions。
- 按同后缀的 `dev-…` ID 查询：`not_installed`。
- 不能据此认定绑定错乱；可能是标识类型/查询解析差异（plugin app ID vs dev app ID）。需要
  核对真实插件工具扫描入口、安装快照，以及开发态 `dev-…` 标识的区分。
- 生产 rc2 至 16:57:02 UTC：仍只有探针相关的 `initialize=401` 和 discovery 200 / 根路径 404；
  没有 `tools/list`。
- 当前最高优先级：合法真实 OAuth / 工具扫描证据。不改 Auth0，不重复建议 reconnect，未证实
  根因前不宣称修复。

## 2026-12-11 17:39:50Z 决定性证据与 Host/Origin 修复

真实 ChatGPT 请求：

- `openai-mcp/1.0.0 POST /mcp`，`rpc=[server/discover]`，`status=421`。
- 服务日志：`Invalid Host header: $PUBLIC_HOST`。
- 失败点：MCP SDK 1.30.0 `TransportSecurityMiddleware._validate_host`。

根因：反向代理后的公网 Host 未进入 SDK 的 Host allowlist。修复：

- `_transport_security(public_url)` 严格解析 `--public-url`：只允许 http/https、具体 hostname，
  拒绝 userinfo 和 `*`。
- `allowed_hosts` 保留 loopback 原有 `127.0.0.1:*` / `localhost:*` / `[::1]:*`，只追加配置的
  public host（无端口与显式端口）。
- `allowed_origins` 保留 loopback 原有值，只追加配置的 public origin；不凭猜测加入其他域名。
- `enable_dns_rebinding_protection=True`；不增加 wildcard host/origin，不改 JWT/owner/scope。

Focused 回归（`tests/test_account.py::TransportHostTest`）：

| 场景 | 结果 |
|---|---|
| 合法 public Host + 有效 JWT | 200；`tools/list` 返回 34 个工具 |
| 合法 public Host + 无 token | 401（未认证不执行） |
| bad Host + 有效 JWT | 421 |
| bad Origin + 有效 JWT | 403 |
| 缺 `rdr:connect` scope + 合法 Host | 401/403 |
| `server/discover` + 有效 JWT | 到达 SDK；SDK 1.30 返回 200 + JSON-RPC `-32602 Invalid request parameters` |

`server/discover` 没有实现自定义 handler，不虚构返回语义；等待 ChatGPT 后续真实
`initialize`/`tools/list` 请求。421 根因已在代码中修复；真实 ChatGPT 端到端仍未验收。

## 2026-12-11 rc3 生产部署与真实 ChatGPT 工具发现

Controller 已部署 rc3（commit `4aadf59` / Host fix `9154abb`，wheel SHA-256
`ede186dde253c5f9580af5e34e5fbd45d6c47bf8e1bf3e2de59cd0b86f99fc85`）：

| 检查 | 结果 |
|---|---|
| Relay | 3/3 `online/ready` |
| registry | unchanged |
| public PRM | 200 |
| 匿名请求 | 401 |
| 回滚 | rc2 运行环境保留 |
| ChatGPT Refresh tools 后 `server/discover` | 400；SDK 未实现该扩展，客户端正常 fallback；未新增 handler |
| `initialize` | 200，两次 |
| `notifications/initialized` | 202 |
| `tools/list` | 200，`count=34` |
| Host 421 | 不再出现 |
| 真实 Auth0 token | 已通过 SDK 访问生产 Gateway |

P0 的“ChatGPT 发现不到工具”阻塞已解除：真实 ChatGPT 请求到达 Gateway，认证通过，工具列表
返回 34。仍待 controller 验证 UI 与真实 tool call（`list_devices`、`start_process`、
`read_process_output`）；在这些完成前不宣称完整终端验收。

脱密复盘见 [`chatgpt-tool-discovery-postmortem.md`](chatgpt-tool-discovery-postmortem.md)。

隐私 / 远端历史限制：

- PR #204 / #205 的完整 diff、PR 文本和当前分支树已核对：没有内部地址、真实账号、token、
  原始日志或私有探测路径。
- 旧分支 `feat/rdr-p0-chatgpt-tools-20261211`（PR #202）保留早先验证文档的远端历史；按指示
  不做 force-push 或历史重写，旧 commit 仍可按 SHA 访问。当前修复以 #204 的干净分支为准。

## 2026-12-11 真实 ChatGPT E2E 验收通过（P0 接入）

Controller 交叉核实：

| 检查 | 结果 |
|---|---|
| rc3 部署 | 已部署；rc2 回滚保留 |
| ChatGPT Refresh tools | 实际导入 34 tools（Read 19 / Write 15） |
| 新 Try in chat 会话，仅用 RDR | `list_devices`：3/3 `online/ready` |
| `doctor` | 成功（`device-A`） |
| `start_process` | `wait_seconds=0`；`printf RDR_RC3_E2E_OK; sleep 2; hostname` |
| `read_process_output` | `cursor=0`，使用匹配的 `execution_id`/`epoch`；得到 marker、真实 hostname |
| 结果 | `state=exited`、`exit_code=0`、`eof=true` |
| Gateway rc3 journal | `openai-mcp/1.0.0` 对上述 4 个 `tools/call` 均 200 |

P0 接入通过。以下仍按原计划推进：33/33 RDC 契约矩阵、host-A/host-B 两台设备、图片/文件/UI
验证、真实 hc agent 管理及跨会话恢复、RDR First / RDC fallback。RDC 保留为 fallback；
生产改动仍由 controller 审核。已通过的 P0 测试和真实调用不重复开发。

## 2026-12-11 start_process 断连窗口复现

真实观察：同一 ChatGPT 会话、不同设备，各一次 `start_process` 返回 `[offline] connection
closed` 且提示结果不确定；原 `execution_id`/epoch 查询均为 `not_found`；设备恢复，复盘记录
epoch 不变。不得重放原调用或跨 provider 重放。

本地隔离复现（`tests/test_start_registration.py` 5 passed；`tests/test_start_recovery.py` 1 passed）：

| 窗口 | 复现 | 结果 |
|---|---|---|
| Runtime 登记前断连 | 只写 `process.start` header、声明 payload 但从不发送，随后断开 | `get_process` 原 id/epoch → `not_found`；请求未登记 |
| 完整请求、回复丢失 | 发送完整 `process.start` 后立即断开、不读回复 | 新连接 `get_process` 原 id/epoch → 记录可查；启动已登记 |
| 登记前断连后同 id+epoch 重试 | 部分请求断开，再以同一 id/epoch 发起 | 记录仍保留时重试成功；marker 只写一次 |
| 登记后丢回复再重试 | 完整请求已登记，重试同一 id/epoch | 返回原记录；marker 只写一次 |
| 已确认启动、stdout 读断连 | MCP 层返回原 record；不再发 stderr 请求 | id/epoch 保留；`output_errors` 记录 |

层级结论：rc3 的 MCP handler 仅在设备端 `process.start` 返回确认前捕获 `connection_closed` 时
添加 `may have happened`。真实调用已到达 Gateway 的 MCP handler。Gateway 等待设备启动确认时
设备通道已关闭。现有证据无法判断 Gateway↔Relay 控制连接、数据通道或 Relay↔Runtime TCP
何处先断开，也无法从后续 `not_found` 区分未登记、登记延迟和记录裁剪。
两条网络路径的首轮 ICMP/TCP 观测不同、第二轮无有效样本；仅为观察，不作为根因，也不据此切
Gateway。

恢复/fallback 判据见 `rdr-first-delivery-plan.md` P1-5：有记录则继续；当前查询未找到记录时
不能自动以同 id 重试（记录裁剪后同 id 可重新执行），只读可重试、有副作用需确证未执行；
epoch 变化时旧 runtime 可能已执行，不重放；跨 provider fallback 只在有确证未提交/未执行时
安全。`start_process` 的错误文案已补充记录保留、epoch 变化和跨 provider 条件。

## 2026-12-11 33 项 RDC 契约

逐项矩阵见 [`rdc-33-tool-matrix.md`](rdc-33-tool-matrix.md)。接手时有 21 项同名和 12 项缺失。
PR #205 注册 33 个工具名，矩阵逐项记录候选实现、证据和剩余差异。

审查回归：新增的 `get_tool_result` 测试在修复前复现了错误 epoch 查询仍成功。修复后，省略
epoch 保持原有查询行为，匹配 epoch 返回原记录，旧 epoch 返回 `[stale]`。隔离源码快照的
23 项定向测试通过，覆盖该回归、四个断连窗口、下载大小上限、文本文件读写、MCP PNG/JPEG、
Relay PNG 和双账号 `who_am_i`／设备 owner 隔离。

## 2026-12-13 T1.4 真实 RDR 文件读写（lemon_32t）

主控在 `lemon_32t` 经真实 RDR 执行 `write_file`、`read_file` 和 `get_file_info`：

- 写入 UTF-8 三行内容，共 57 bytes；完整读回与写入一致。
- `offset=1 length=2` 返回第二、三行；`offset=-1 length=1` 返回第三行。
- `get_file_info` 返回 `lines_complete=true`、`lines=3`、mode `0600`。
- 临时文件已 `unlink`，再次检查不存在；调用 exit 0。

这只证明 RDR 文件工具在当前真实设备上的写入、完整读回、按行 offset/length（含负 offset
取尾部）和清理行为；不是 ChatGPT UI 验收，也不覆盖 PDF/Office/URL。
