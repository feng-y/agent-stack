# RDR 1.1.0rc1 账号配对结果

## 本地变更

基线为 `3650349`。控制方持有 [配对计划](account-pairing-plan.md)。

| 阶段 | 本地提交 | 实现与证据 |
| --- | --- | --- |
| P1 | `8667fdd` | `rdr account login/status/list/logout` 和 MCP SDK。Gateway 验证 API access token，并保留 `iss`、`sub` 和 API scope。P1 的账号和 Gateway 测试共 9 项通过。 |
| P2 | `2ce16c6` | `rdr account pair/revoke`、独立 Relay token、registry 写锁、管理员 `bind-owner`。P2 的账号和 Gateway 测试共 11 项通过。 |
| P3 | 当前结果文件所在提交 | Keycloak 浏览器 device grant、loopback 回归、Linux/macOS installed-wheel CI 和 `1.1.0rc1` 候选包。 |

## 验证

| 检查 | 结果 |
| --- | --- |
| HTTPS 签名 fixture | 两个 subject 共用同一邮箱，各自登录和操作自己的设备。Gateway 拒绝未知 subject、错误 issuer/audience/signature、过期 token、ID token、machine token、缺少 API scope 的请求，以及跨 owner 调用。 |
| Device grant | 测试覆盖 `authorization_pending`、`slow_down`、到期和可选 audience 参数。CLI 用 access token 登录并 refresh。测试核对目录及文件权限和日志。 |
| Registry 与 Relay | 并发运行 Gateway 登记、重复登记、本地管理员登记、撤销和绑定。registry 保留所有成功写入，冲突只有一个登记成功。管理员绑定保留原 Relay token。Gateway 重启后，Relay 重连并读回原 Runtime 执行记录。撤销关闭连接并拒绝重连。测试通过本机 Runtime 连接继续给已启动的进程写入 stdin，并读回输出。 |
| 真实 Keycloak 26.0.8 | 安装后的 Linux Python 3.12 wheel 上，Keycloak fixture 4 项通过、1 项跳过。Chromium 驱动两个测试用户通过实际浏览器表单登录和同意。CLI 使用 Keycloak 的 JWT access token，并完成 refresh、配对、owner 隔离和撤销。原有 client-credentials fixture 同时通过。跳过项是 Keycloak 子类里由默认 Gateway 测试覆盖的传输测试。 |
| Linux POSIX suite | Python 3.10.12 与 3.12.11 各通过 141 项，跳过 6 项可选 fixture，各通过 9 项 subtest。包括 legacy 直连 MCP stdio、loopback no-auth 和 legacy OIDC scope。 |
| MCP 依赖下限 | Python 3.13 的已安装 wheel 使用 MCP SDK 1.26.0。账号登录与 access token 验证 2 项通过。 |
| Core wheel | Python 3.10 在全新 venv 安装 core wheel。`rdr account pair --help` 和 `rdr-gateway device --help` 通过。该 venv 没有 MCP 依赖。 |
| macOS | [.github/workflows/rdr-platforms.yml](../../.github/workflows/rdr-platforms.yml) 配置 Ubuntu/macOS × Python 3.10/3.12。每个 job 构建并安装 wheel，再运行 HTTPS 配对 fixture 和 POSIX suite。PR #195 上 `baa3802` 的四组 job 全部成功（run 48514209572）。修复后的 CI 见下方独立验收一节。 |

默认 suite 从安装包加载 RDR。初次运行在本机 stdio 场景收到信号，基线也复现。使用独立父 shell 运行 pytest 后，两组 suite 完整通过。Python 3.10 的 GDB PTY 测试报告了一条 asyncio 清理 warning。Keycloak 和真实 HC fixture 单独启用。原始测试输出保存在本地 `.scratch/rdr-account-pairing/`。

```bash
cd rdr
python -m pip wheel --no-deps . --wheel-dir dist
python -m pip install pytest 'dist/rdr_runtime-1.1.0rc1-py3-none-any.whl[mcp,system]'
RDR_EXPECT_INSTALLED=1 python -m pytest -q --ignore=tests/test_conpty_contract.py
```

真实 Keycloak 验证使用独立 loopback 进程、临时 realm、临时 registry 和一日有效的 fixture 证书。测试启用 `RDR_KEYCLOAK_URL`、`RDR_KEYCLOAK_ADMIN_PASSWORD`、`RDR_KEYCLOAK_BROWSER=1`，并在 wheel venv 安装 Playwright 和 Chromium。

```bash
RDR_EXPECT_INSTALLED=1 python -m pytest -q tests/test_gateway_keycloak.py
```

## 候选包与上线前置条件

- Wheel 为 `rdr/dist/rdr_runtime-1.1.0rc1-py3-none-any.whl`。SHA-256 为 `01b819a460a6aea0ba696023cfb5725688caf9a1ea2c540ee1a132eab37a0d09`。
- sdist 为 `rdr/dist/rdr_runtime-1.1.0rc1.tar.gz`。SHA-256 为 `6a65a2700afe5847a43a4d2629f08db40a1078f9ff31bd553f50eb0dde2f8e11`。
- Auth0 采用 Native Device Code grant 和 custom API 的 RFC 9068 access token profile。Gateway 还要求显式配置 public client ID 和已验证 subject。真实 Auth0/Google 登录、生产 DNS 与证书待 owner 在 staging 验证。 [Auth0 Device Authorization](https://auth0.com/blog/device-authorization-flow-rust-cli-axum-api/) · [Auth0 access token profiles](https://auth0.com/blog/jwt-access-tokens-profiles-now-in-ga/)
- [部署清单](../DEPLOYMENT.md#17-account-gateway-与设备配对) 记录隔离 staging、DNS、证书、owner 迁移、切换和回退。现有 gateway host、Runtime、SSH 和 credential 未参与测试。提交均在本地。
- `rdr account logout` 删除本机账号凭据。IdP 登录会话和 refresh token 的远端撤销由 IdP 管理。登记响应丢失时，owner 或管理员可撤销该 ID，再用新 ID 配对。文件凭据路径经过验证，实际 macOS Keychain 和 Linux Secret Service 尚未验证。

## 独立验收（review owner，基线 `baa3802`）

验收方没有采信开发报告的结论。验收方阅读了 `3650349..baa3802` 的实际 diff，在本机重跑测试，并对每个可疑点先复现、再修复。

### 已修复的缺陷

| 缺陷 | 复现 | 修复与回归 |
| --- | --- | --- |
| 账号模式的 Gateway 拒绝刚签发的 access token。`leeway=0` 让 PyJWT 拒绝 `iat` 晚于 Gateway 当前时间的 token。Gateway 时钟只要比 IdP 慢不足 1 秒，`login` 后紧接的 `/account` 请求就可能返回 401。 | IdP 时钟快 2 秒（`iat=now+2`）的有效 token 被拒绝，原因是 `ImmatureSignatureError`。 | `OIDCVerifier` 不再校验 `iat`，`exp` 仍按 0 秒 leeway 校验。RFC 9068 只要求资源服务器校验 `exp`。`test_verified_subject_and_access_token_type` 改用 `iat=now+2` 的 token。旧代码上该测试失败（401 != 200），修复后通过。已过期 token（`ttl=-1`）仍返回 401。 |
| Gateway 在 refresh 时不可达，会让用户永久掉线。`_current` 先向 IdP refresh，再请求 Gateway `/account` 核对身份，核对成功后才保存。IdP 轮换 refresh token 后旧 token 失效（Auth0、Keycloak 的 rotation 都是这样）。Gateway 超时或返回 5xx 时，新 token 只存在于内存中，随异常丢失。Gateway 恢复后 CLI 仍然失败，只能重新 `login`。该缺陷由独立 reviewer 发现，验收方复现。 | fixture IdP 轮换 refresh token。停掉 Gateway 后运行 `status`，再在原端口重启 Gateway 并运行 `status`。第二次 `status` 返回 "account refresh expired or was revoked"。 | `_current` 先保存 refresh 得到的 token，再核对 Gateway 身份，核对逻辑不变。`test_device_login_list_refresh_logout` 加入 Gateway 停机与重启的步骤。旧代码上该测试失败，修复后通过。 |
| OS credential store 拒绝首次写入后，CLI 卡死。典型场景是 SSH 会话中锁定的 macOS Keychain。`login` 先写入 `{"keyring": true}` marker，再写入 Keychain。Keychain 写入失败后 marker 留在磁盘上，此后每次 `login` 和 `logout` 都失败，只能手工删除 profile。 | 用一个可用但拒绝写入的 backend 运行 `login`、再次 `login`、`logout`。三步全部失败，profile 只剩 marker。 | 首次保存时如果 credential store 拒绝写入，CLI 在 stderr 提示一行，并改用 `0600` 私有 profile 文件。已经在用 Keychain 的 profile，refresh 时写入失败仍会报错。新增 `CredentialStoreTest`，旧代码上失败，修复后通过。 |

另一项小修改：账号模式的 `Usage.record` 原先在跳过被拒绝调用时，也跳过了 `--verbose` 的 `rdr.mcp.call` 日志。现在先记录日志，再按 owner 跳过统计。1.0 的行为是每次调用都记录日志。

### 核验后无需修改的项

- Token 校验。代码要求 `iss` 精确匹配，`aud` 包含配置的 API audience，并要求 `exp`、`iss`、`aud`、`sub` 存在。签名算法只允许非对称算法。账号模式要求 `typ=at+jwt` 且带 `client_id`，或者 Keycloak 的 `typ=JWT` 加 `typ=Bearer` claim 且带 `azp`。client 必须等于 `--account-client-id`，`sub` 必须在 allowlist 中。代码拒绝 `@clients`、`gty=client-credentials` 和 `service-account-*`。Auth0 官方 access token profile 文档确认 RFC 9068 profile 的 header 为 `at+jwt`，claim 使用 `client_id` 而不是 `azp`，且不包含 `gty`。PyJWT 2.15.1 的 `PyJWKClient` 拒绝重定向。
- Owner 隔离。全部 34 个 MCP tool 都经过 `RDRTools.call` 或 `allowed()`，二者调用同一个 `device_authorizer`。没有 tool 绕过它直接调用 `devices.client`。对未知设备和别人的设备，账号模式返回相同的 `denied`，不暴露设备是否存在。`Usage(scoped=True)` 不记录被拒绝的调用，也不记录无设备的调用。`stats`、`get_recent_tool_calls` 和 `reconnects` 按当前 owner 过滤。`epochs` 缓存按设备 ID 区分，读取它之前已经完成授权。HTTP enroll 和 revoke 在目录 `flock` 下读取、修改并写回 registry。重复的设备 ID（包括已撤销的）返回 409。revoke 要求 owner 匹配。账号模式使用 `stateless_http`，所以每个请求都从自己的 auth context 读取 token。
- 撤销与重连。registry 变化后，`refresh_registry` 在 token digest 或 owner 变化、或设备被撤销时关闭控制连接、数据通道和缓存的 client。`handle_agent` 在每次 hello 前重新加载 registry。
- Legacy 1.0 兼容。不带 `owner` 的设备在 legacy OIDC scope Gateway 和 loopback `--no-auth` Gateway 上行为不变。带 `owner` 的设备在这两种 Gateway 上都被拒绝（fail closed）。
- Device flow。Auth0 文档中 `authorization_pending` 返回 403，`slow_down` 返回 429，`expired_token` 之后返回 `invalid_grant`。客户端按响应 body 的 `error` 分支，不依赖状态码，并在 `expired_token` 时停止轮询。

### 已知低风险项（未修改）

- 登记请求在 Gateway 写入 registry 之后才超时或断开时，CLI 只显示 "account request timed out"。同一 ID 重试返回 409。处理方式已写在部署清单中：先撤销该 ID，再换新 ID 配对。CLI 的超时提示没有给出这条指引。
- 无法解析为 JSON 的本地 profile 会让 `login` 和 `logout` 都失败，需要手工删除该文件。`write_private` 使用原子替换并 fsync，正常写入不会产生这种文件。
- refresh 后，如果 Gateway 报告的 subject 与 profile 不一致，CLI 报错，但新 token 已经保存。Gateway 始终按 token 中经过验证的 `sub` 授权，所以这种情况不会扩大权限。符合规范的 IdP 不会为另一个账号的 refresh token 签发 token。
- Gateway 的 OIDC discovery 使用 `httpx` 且 `trust_env=False`，不读取 `HTTPS_PROXY`。1.0 使用 `urllib`，会读取代理环境变量。JWKS 仍经 `PyJWKClient` 获取，仍会使用代理。依赖代理才能访问 IdP 的 legacy OIDC Gateway 需要直连 IdP。legacy Gateway 使用 `--no-auth` 时不受影响。

### 复验（全部修复后，候选 wheel `01b819a4…`）

原始输出保存在本地 `.scratch/review/`（`final-wheel310.log`、`final-wheel312.log`、`final-keycloak312.log`）。

| 检查 | 结果 |
| --- | --- |
| Linux 已安装 wheel，Python 3.10.12 和 3.12.11（fresh venv，`RDR_EXPECT_INSTALLED=1`） | 各 142 passed，6 skipped，9 subtests passed |
| 真实 Keycloak 26.0.8，已安装 wheel，Python 3.12，Chromium 浏览器 device grant | 4 passed，1 skipped。验收方用同一 tarball 在新 loopback 端口启动全新实例，使用新数据目录和新生成的 fixture admin 密码。原开发实例未参与。 |
| 修复前对照 | 三个回归在 `baa3802` 代码上失败，修复后通过 |
| GitHub Actions，PR #195，`d54cc1c` | Ubuntu/macOS × Python 3.10/3.12 四组 job 全部成功（run 48516913291）。每组构建并安装 wheel，再运行包括 HTTPS 配对 fixture 的 POSIX suite。 |

### macOS credential store 的证据边界

- Controller 在 Mac 真机上用 `baa3802` 做了原生 Keychain fixture 验证。验证使用单独的临时 keychain 和 synthetic record，覆盖 `Account._save`、`_current` 和 `logout`，证明真实 backend 能保存 marker、读回凭据并删除。该验证没有使用默认用户 Keychain，也没有覆盖锁定或交互授权提示。
- 本次修复改变了 `_save` 中 credential store 写入失败的分支，成功分支的行为不变。refresh 只调整了保存时机。Controller 在 `a4e9004` 上用同一 fixture 重跑并通过。日志保存在 Mac 的私有 deployment evidence 目录。锁定状态的默认用户 Keychain 只用 fake backend 验证过，未在真机验证。
- Linux 目标机没有 Secret Service daemon，原生 Secret Service 集成未验证。文件凭据路径已验证。

staging 安装、配对、owner 隔离、重连、撤销和回滚的真实验收见
[account-staging-results.md](account-staging-results.md)。
