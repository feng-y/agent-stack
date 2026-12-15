# Gateway 调用历史持久化结果与回滚发布（2026-12-13）

本文件记录 R8：Gateway 的调用历史从纯内存改为可选的有限持久化。历史只用于诊断和统计，
不记录命令、输出、文件内容、token 或凭据。

## 1. 实现

- `Usage(recent=1000, path=...)`：内存保留最近 1000 条；`--usage-history PATH` 时把每条
  记录追加为 JSONL。
- 统计口径是 retained window：deque 淘汰旧条目时同步扣减 `calls`/`failures`，重启后只
  从回载的同一窗口重建计数；`get_usage_stats().since` 取窗口内最早 `at`。因此同一窗口
  在重启前后 `calls`、`failures`、`since` 一致。
- 无 `path` 时也使用 retained-window 统计，这是对旧“进程生命周期累计”口径的明确改变；
  `reconnects` 仍保持进程生命周期，不随窗口淘汰。
- 回载严格校验 `tool`、`device`、`at`、`ok`、`error` 的存在与类型；坏行、缺字段、类型
  错误跳过。scoped 模式跳过 `denied` 和 `device=None`，避免 KeyError 或错误计数。
- 文件以 `0600` 创建；达到保留数 2 倍时原子重写压缩。截断的坏行跳过，不影响其余记录。
- 写失败只记录 warning，不改变工具结果。
- 记录字段：tool、device、at、ok、error、bytes、first_output_ms、timings、elapsed_ms。
  不含工具参数、命令、输出、文件内容、token 或凭据。
- `reconnects` 仍是进程内计数，不跨重启。
- `get_recent_tool_calls` 仍最多返回 100 条；历史深度 1000 用于统计和筛选。

## 2. 测试

- `tests/test_usage_history.py`（6 项）：
  - `recent=2` 记录 3 条（含一次失败）时，淘汰后的 `calls`/`failures`/`since` 在重启
    前后完全一致；旧实现会把被淘汰的条目仍计入 `calls`，且 `since` 停在进程启动时间；
  - 合法 JSON 但缺 `device`/`error`、`ok`/`at` 类型错误、scoped `denied` 和无 device
    回载均跳过，不抛 KeyError、不错误计数；
  - 2 倍上限、原子压缩、`0600` 权限；
  - 写失败不影响调用；
  - 真实 Gateway 重启后 `get_recent_tool_calls` 仍能看到重启前调用。
- 在最新 `main`（含图标）上重跑：`tests/test_usage_history.py` 与图标 wire test，
  5 passed。
- 本机全量测试以 PR CI 四平台结果为准。

## 3. 制品

- 统计口径修复后从合入的 `main` 重新构建：
  `rdr_runtime-1.1.0rc3-py3-none-any.whl`，SHA256
  `53e199fbb3a9fabc56960129011b8907c11e5d26903c0fadff8b34fe75a29273`。
- 已确认 wheel 内含 `_uncount`/`_valid`；安装后的 wheel 上
  `tests/test_usage_history.py` 6 passed。
- 原 #223 制品 SHA256
  `52dff999e339ce83b8db58a4b5c28a783c7dffae4926af3457319ee03d7181fe` 带有旧的累计
  计数缺陷，**不得直接部署**。
- 版本字符串仍与生产相同，必须按 SHA 和 `COMMIT` 识别，不能只看版本号；部署前以实际
  制品 SHA 为准。

## 4. Gateway 独立部署

只影响 Gateway。设备 Relay/Runtime 不升级、不重启。

1. 确认 Gateway 服务用户和 unit：

```bash
systemctl show -p MainPID -p ExecMainStartTimestamp -p User rdr-account-gateway.service
grep -E '^ExecStart=' /etc/systemd/system/rdr-account-gateway.service
```

2. 为新 venv 安装 wheel，确认服务账号可导入：

```bash
python3 -m venv /opt/rdr-account-gateway/venv-main-<commit>
/opt/rdr-account-gateway/venv-main-<commit>/bin/python -m pip install <wheel>
/opt/rdr-account-gateway/venv-main-<commit>/bin/python -c 'import rdr; print(rdr.__version__)'
/opt/rdr-account-gateway/venv-main-<commit>/bin/rdr-gateway --help >/dev/null
```

3. 准备历史目录，所有者为服务用户，权限 `0700`：

```bash
install -d -m 700 -o <service-user> -g <service-group> /var/lib/rdr-gateway
```

4. 备份 unit；只把 venv 路径和一个参数改为：

```text
--usage-history /var/lib/rdr-gateway/usage.jsonl
```

保留原 `--registry`、`--agent-listen`、`--http-listen`、TLS、OIDC、public URL 和
client/subject 配置不变。

5. `daemon-reload` 后只重启 Gateway；等待 `gateway.listening` 和 401 discovery 正常。

## 5. 验收

1. 通过真实 MCP 调用一次只读工具，确认 `get_recent_tool_calls` 有一条新记录；
2. `stat -c '%a %U' /var/lib/rdr-gateway/usage.jsonl` 为 `600` 和服务用户；
3. 重启一次 Gateway，重新查询 `get_usage_stats` / `get_recent_tool_calls`，确认重启前的
   记录仍在，`since` 为保留历史的最早时间；
4. 检查文件不含命令、输出、文件内容或 token；
5. 记录请求数、工具成功、执行完成和端到端时延的口径；不把工具成功当作业务完成。

## 6. 回滚

1. 恢复 `/var/backups/rdr-auth0/rdr-account-gateway.before-main-<commit>.service`
   （或本次实际备份）；
2. `systemctl daemon-reload && systemctl restart rdr-account-gateway.service`；
3. 旧代码忽略 `--usage-history` 文件和该参数；历史文件可保留供检查，也可删除；
4. 核对 `gateway.listening`、401 discovery、设备 online/ready 和一条只读工具调用。

回滚只动 Gateway；设备 Relay/Runtime 和它们的控制连接不受影响。

## 7. 边界

- 历史是 Gateway 单进程单写者文件；多 Gateway 或多 writer 不在当前契约内。
- 只保留 1000 条；更早的记录被裁剪，不能据此做长期审计或 SLO。
- 文件写入失败不会阻断工具调用，此时历史只保留在内存。
- 不改变 auth、app ID、MCP URL、工具 schema 或设备配置。

## 7. 生产验收（主控，2026-12-13）

- 合入 `66c087d`，wheel SHA256
  `53e199fbb3a9fabc56960129011b8907c11e5d26903c0fadff8b34fe75a29273`；26/26 源码
  匹配，`pip check` 与 `rdr-gateway` 服务账号 import 通过。
- Gateway 使用 `/opt/rdr-account-gateway/venv-main-66c087d`，保留
  `ProtectSystem=strict` 与 `ReadWritePaths=/var/lib/rdr-account-gateway`。
- `--usage-history /var/lib/rdr-account-gateway/usage-history/usage.jsonl`；目录 `0700`、
  文件 `0600`、owner `rdr-gateway`。unit 备份
  `/var/backups/rdr-auth0/rdr-account-gateway.before-main-66c087d.service`。
- 第一次 PID 460108，真实 RDR smoke 退出 0、99 ms，最早记录
  `at=1797161010.210173`。
- 第二次必要重启后 PID 460189：5/5 Ready，Runtime epoch 未变；原 4 条历史保留，
  `since` 未变，实际文件 5 条，字段均在 allowlist，无命令输出；未授权 MCP 返回 401。
- 重启期间一次并发 `yhn start_process` 返回 `cancelled`，没有重放。同一时间窗口 `yhn`
  有一条已退出 0 的 Runtime 记录，但没有 execution ID 关联，不能认定是同一调用。
- 历史从新版部署时开始，没有迁移旧内存数据；不声称重启零影响。
- 结论：R8 的持久化、跨重启保留、权限和 401 行为已通过生产验收；长期 SLO 与更多并发
  场景仍需观察。
