# RDR / ChatGPT 工具发现故障复盘（脱密版）

## 影响与结论

ChatGPT 插件已授权，但显示 0 个工具，无法调用远程设备。RDR Runtime 和 Relay 当时仍可正常工作。故障发生在公网 MCP Gateway 的 HTTP transport security 层，而不是设备执行、DNS 解析或 OAuth 本身。1.1.0rc3 修复后真实 ChatGPT 客户端已完成工具发现与远程命令 E2E。

## 根因与证据

- 真实客户端发送 `POST /mcp`（`server/discover`）时返回 HTTP 421；服务记录 `Invalid Host header`。失败点为 MCP SDK 1.30.0 的 `TransportSecurityMiddleware._validate_host`。
- TLS 反向代理后的合法公网 Host 不在 SDK 默认的 loopback Host allowlist 内，导致客户端请求在工具发现之前被拒绝。此前客户端呈现的连接/DNS 类错误不是已证实的 DNS 故障。
- 修复从明确配置的 public URL 派生精确 Host 和 Origin allowlist，保留 loopback 规则、DNS rebinding protection 与原有 JWT、scope、owner 检查；不使用通配符，不开放未认证工具。

## 真实验收

| 检查 | 结果 |
|---|---|
| 合法 Host + 有效授权 | HTTP 200，发现 34 个工具 |
| 非法 Host / Origin | HTTP 421 / 403 |
| 无 token / 缺 scope | HTTP 401 / 401 或 403 |
| ChatGPT Refresh tools | 导入 34 个工具 |
| 新会话，仅使用 RDR | 3/3 设备 online/ready；doctor 成功 |
| 非阻塞 start_process + read_process_output | 返回真实 marker 和 hostname；exited、exit_code=0、eof=true |
| server/discover 扩展 | SDK 不支持；客户端 fallback 至标准 initialize/tools/list 并成功；不增加伪造 handler |

## 防止复发

1. 部署后在合法公网 Host 上验证授权 initialize、tools/list 和至少一个真实 tool call；只读 discovery/匿名 401 不足以证明插件可用。
2. 保留合法/非法 Host、Origin 和无授权的针对性回归测试；Host/Origin 从同一明确配置派生。
3. 请求级日志只保留请求方法、状态、工具数量、耗时、错误分类等有限元数据，不记录 token、身份值、参数、结果或私有地址。
4. 刷新插件后从新 ChatGPT 会话执行真实 E2E，区分服务返回工具为空与宿主未导入工具；不要在没有真实证据时修改认证或 DNS。

## 后续独立缺口（不改变上述验收结论）

随后同一 ChatGPT 会话在两台设备上分别有一次 `start_process` 返回 `[offline]` / `connection closed`，并提示启动结果不确定。按原 `execution_id` 与 epoch 查询均返回 `[not_found]`，设备随后恢复可用。现有证据还不能确定哪段连接先断开。可靠性回测需区分请求未送达、启动回执丢失和启动确认后读取输出失败。对执行结果不确定的调用，沿原设备、`execution_id` 与 epoch 查询。单次 `not_found` 不能证明未执行。

详见同目录的 `rdr-first-results.md` 与 `rdr-first-delivery-plan.md`。本复盘不含部署地址、真实主机名、账号标识、token、密钥、具体拓扑或原始日志。
