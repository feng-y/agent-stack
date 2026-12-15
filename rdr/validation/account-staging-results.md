# RDR 1.1.0rc1 account Gateway staging 验收

基线 `ae70170`，候选 wheel `rdr_runtime-1.1.0rc1-py3-none-any.whl`，SHA-256
`01b819a460a6aea0ba696023cfb5725688caf9a1ea2c540ee1a132eab37a0d09`。
staging 通过已认证 SSH 在独立 gateway host 上执行；现有 live Gateway 1.0.0、
`7443/8765`、设备 Runtime 的 `19090/19091`、unit 和 registry 均未修改。

## 环境

| 项目 | 值 |
| --- | --- |
| 安装入口 | `rdr/scripts/account-staging.sh stage CONFIG` |
| Gateway listener | `127.0.0.1:17443`（Relay TLS） |
| MCP listener | `127.0.0.1:18443`（HTTPS，仅 loopback） |
| 测试 Runtime | `127.0.0.1:19092`，独立 access config |
| Registry / venv / service | 独立版本化路径和 `*-staging.service` unit |
| OIDC | loopback signed test issuer；**不是 Google/Auth0 验证** |
| 客户端访问 | 已认证 SSH `-L 18443`、`-L 18080` |

真实 DNS、Auth0 tenant/API/app 和 Google social connection 未配置，因此没有切换
live 账号路径。staging 的 signed issuer 只验证协议、配对、owner 隔离和重连。

## 结果

| 检查 | 结果 |
| --- | --- |
| 独立安装 | PASS。wheel hash 校验通过，版本 `1.1.0rc1`；只创建 staging unit、venv、config、registry 和 loopback listener。 |
| Device grant 登录 | PASS。staging device 与客户端分别完成 device grant、profile 写入（目录 `0700`、文件 `0600`）。 |
| 配对与 Relay | PASS。Gateway 登记 `alice` 的测试设备，Relay 连接并 `online/ready`。 |
| MCP 执行 | PASS。`list_devices`、`doctor`、`write_file`、`read_file`、`list_system_processes` 均返回预期结果。 |
| 两个 owner 隔离 | PASS。`bob` 的 `list_devices` 为空，访问 `alice` 的设备返回 `[denied]`，与未知设备响应一致。 |
| 未知身份 | PASS。未在 allowlist 的 `carol` 登录返回 HTTP 401，未保存 profile。 |
| Relay 重启 | PASS。Relay 停止后设备 `online=false/ready=false`；重启后 `online/ready`，Runtime epoch 不变。 |
| Gateway 重启 | PASS。staging Gateway 重启后 Relay 自动重连，Runtime epoch 不变。 |
| 撤销 | PASS。撤销后设备从 owner 列表消失，`doctor` 返回 `[denied]`，Relay 退出并拒绝重连。 |
| 回滚 | PASS。`PURGE=1 rollback` 删除 staging unit、venv、config、registry 和 log；`ARTIFACT_DIR` 中的 wheel 保留。 |
| live 未变更 | PASS。live Gateway 1.0.0 保持 active，unit/registry hash 不变；三个设备 `online/ready`，Runtime epoch 与 1.0 验收一致；`19090/19091` 未改动。 |

## 已知观察

- live 检查中，首次 `doctor` 对两个设备返回 `[error] RDR connection closed`；同一只读调用重试后 PASS，epoch 不变。Gateway journal 同时出现 standalone SSE writer 的 `ClosedResourceError`。该现象未在本次验收中表现为稳定可复现缺陷，未修改 live 服务，也未重放有副作用的执行。
- staging 的 signed issuer 和临时账号/Relay token 已清理；候选 wheel 保留在 staging artifact 目录，可用于后续真实 IdP 验证。
- 真实 Google/Auth0 验证仍阻塞于：Cloudflare DNS API 权限、Auth0 tenant/API/app、Google social connection、公开 client ID、API audience 和至少两个已验证 subject。

## 复现

```bash
cp rdr/scripts/account-staging.env.example /secure/account-staging.env
chmod 600 /secure/account-staging.env
# 填写 SSH target、版本化路径、证书、issuer/audience/client/subject

bash rdr/scripts/account-staging.sh preflight /secure/account-staging.env
bash rdr/scripts/account-staging.sh stage /secure/account-staging.env
bash rdr/scripts/account-staging.sh status /secure/account-staging.env
PURGE=1 bash rdr/scripts/account-staging.sh rollback /secure/account-staging.env
```

staging listener 只绑定 loopback；测试通过已认证 SSH forwarding。不要把 staging
或 legacy no-auth MCP 暴露到公网。
