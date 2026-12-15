# RDR 长连接恢复结果（2026-12-13）

基线：`origin/main` `b8ac581`。本文件记录脱密后的生产观测、隔离复现、最小修复、测试与
仍未验证的边界。设备名、账号、凭据与部署细节不进入本文件。

## 1. 生产观测（脱敏）

**2026-12-13 用户事实修正。** Mac 的 48 次 offline 和 45 次心跳 `TimeoutError` 来自用户
关机，是预期离线，不是 RDR P0 稳定性故障。没有逐事件映射，本文件不做逐次归因。长期运行
设备是 `lemon_32t`、`lemon_hnsw`、`yhn`、`yhn2` 四台；Mac 的验收只要求开机/登录/网络
恢复后自动接入并复用原设备身份，不要求关机期间在线，也不修改电源策略。

- 控制链日志：Mac `gateway.device_offline` 48 次，其中 45 次原因为心跳 `TimeoutError`；
  `relay_sessions` 49。同一窗口另外三台约各 2 次，另一台 0 次。这些数字保留为历史观测，
  不再作为 RDR 稳定性故障证据。
- Runtime epoch 在窗口内未变化；Relay 每次掉线后都重新建立控制连接
  （sessions = offline + 1）。这与关机后重新开机再接入的顺序一致，但没有逐事件映射，
  不据此断言每一次都是关机。
- Mac 由 launchd 自动启动并保活，另有独立的 `caffeinate` assertion；不修改全局电源策略。

## 2. 机制判断

Gateway 的 `_control` 以 `3 × heartbeat`（默认 15 s）为静默窗口：窗口内没有
`relay.status` 就记录 `TimeoutError` 并关闭该控制连接。生产观测只能证明“Gateway 在 15 s
内没有收到控制帧”，它同时符合以下两类原因：

1. 设备进程整体冻结：主机休眠、进程被挂起或网络路径中断。此时 Relay 无法发送任何帧，
   Gateway 的掉线判断是事实，不是协议缺陷。
2. 旧实现的协议缺陷：Relay 的心跳发送被本地 readiness `probe()` 串行阻塞。`probe()` 每次
   新建一个本地 client，最长等待 10 s；当它比 Gateway 静默窗口更慢时，控制连接仍然健康，
   设备却被判离线并反复重连。

第 2 类已在本机复现，是独立于 Mac 的协议缺陷。Mac 的第 1 类已由用户确认为关机导致的预期
离线；不再要求解释 Mac 的每一次 `TimeoutError`。四台常驻设备的异常掉线仍需要按同一机制
区分预期维护重启/关机与异常断连。

## 3. 本地复现（修复前）

Fixture：真实 `rdr-gateway` + `rdr-server` + 进程内 `RelayAgent`，Gateway heartbeat 0.5 s
（静默窗口 1.5 s）。只把 `RelayAgent.probe()` 放慢到 2 s，Runtime 与 TCP 控制连接均正常。

修复前观测：

```text
{'device': 'slow', 'online': False, 'ready': False, 'relay_sessions': 2}
```

设备在 Runtime 可用、控制连接可建立的情况下被判离线，并发生第二次连接。根因是
`heartbeat()` 先 `await self.probe()` 再发送 `relay.status`，第一次状态帧已经晚于静默窗口。

## 4. 修复

`rdr/src/rdr/relay.py`：

- readiness probe 与心跳发送解耦。`probe_loop()` 按自己的节奏采样 Runtime，保存最近一次
  `{ready, error, identity, epoch}`；`heartbeat()` 每 `interval` 发送最近一次状态。
- 首帧最多等待 `interval`：probe 很快时首帧仍带真实 readiness；probe 更慢时先发送
  `ready=false, error="no probe yet"`，presence 不再被阻塞。
- 断开时同时取消并回收 heartbeat 与 probe 任务。
- 该 probe 只读，不重放业务命令；at-most-once 与 epoch fencing 不变。

`rdr/src/rdr/gateway.py`：

- `gateway.device_offline` 增加 `session_seconds`、`last_seen_seconds`、`beats`（本次会话
  收到的 `relay.status` 数）。部署后，若仍出现 `TimeoutError` 且 `beats` 很高，说明整个
  Relay 进程或网络路径在此前一直正常、随后整体静默，指向主机休眠/网络中断；若 `beats`
  很少，则指向连接建立后从未上报 readiness。日志不含命令、输出、文件内容或凭据。

修复后同一复现：

```text
online=True, ready=True, relay_sessions=1; gateway.device_offline beats>0
```

## 5. Token 与刷新边界

- ChatGPT 的 OAuth access token 由 ChatGPT 自己持有和刷新；Gateway 只做无状态 JWT 校验
  （iss/aud/exp/signature）。RDR 不在服务端刷新 ChatGPT token。token 过期时 Gateway 返回
  401，客户端应刷新后重试；刷新失败或缺少 `offline_access` 时需要重新授权。该路径本轮
  没有用真实 1/8/24 h ChatGPT 会话验证。
- 本地 `Account._current()` 只在自己的 profile 上刷新：`expires_at > now + 15` 时直接复用；
  进入 15 s 窗口后刷新一次并先保存轮换后的 refresh token。`private_directory` 对 profile
  目录持有 `flock`，同一进程的并发调用和跨进程调用都会串行化，因此不会用同一个 refresh
  token 并发刷新。
- 新增 `tests/test_account.py::AccountRefreshWindowTest`：
  - `test_access_token_lifetimes_reuse_until_the_skew_window`：1 h / 8 h / 24 h 三种
    `expires_at` 都不刷新；`expires_at == now + 15` 时刷新一次，并持久化轮换后的
    refresh token。
  - `test_concurrent_expiry_refreshes_once`：两个并发 `_current()` 只触发一次 refresh，
    两者都拿到新 token。
- 这些是用可控时钟模拟的过期逻辑，不是 1/8/24 h 真实长期在线验证。

## 6. 执行恢复（沿用 #208）

`start_process` 断连后的 fresh-channel `get_process(execution_id, epoch)` 恢复、`not_found`
只表示查询时刻无记录、epoch 变化不重放、at-most-once 语义已在 #208 实现并由
`tests/test_start_recovery.py`、`tests/test_start_registration.py`、
`tests/test_data_channel_fault.py` 覆盖。本轮没有新增重试或重放路径。

## 7. 测试

本机 Python 3.10，`pip install -e 'rdr[mcp]'` 的临时 venv：

```text
PYTHONPATH=src python -m pytest -q
193 passed, 8 skipped, 1 failed, 9 subtests passed
```

唯一失败为 `tests/test_rdc_compat.py::RDCCompatTest::test_device_id_and_pid_aliases`
（`[unsupported] server does not support system.process.v1`）。用 `git archive origin/main`
的干净源码在同一 venv 重跑，同样失败，确认是当前 venv 缺少 system 能力造成的既有环境
差异，不是本次改动引入。

CI（`rdr-platforms`）四组 job 全部通过：Ubuntu 3.10/3.12（约 1m46s/1m54s）、macOS
3.10/3.12（约 2m28s/2m51s）。CI 安装 `rdr[mcp,system]` 并对安装后的 wheel 运行
`tests -q --ignore=tests/test_conpty_contract.py`。

新增 / 变更的 focused tests：

- `tests/test_relay_heartbeat.py::SlowProbeHeartbeatTest::test_slow_probe_keeps_control_presence`
  （修复前失败，修复后通过；同时断言 offline 事件带 `beats`）。
- `tests/test_account.py::AccountRefreshWindowTest`（2 passed）。

## 8. 未验证 / 边界

- Mac 离线已由用户确认为关机。本修复不保证关机设备在线；它消除的是“本地 probe 慢导致
  健康控制连接被判离线”这一类独立误判。Mac 只验收开机/登录/网络恢复后自动接入和身份
  复用，不再做 Mac 网络根因专项。
- 没有在四台常驻设备执行修复后的 100 次无副作用短命令与断连注入；没有生产部署。
- 没有用真实 ChatGPT 会话验证 1/8/24 h token 过期、重新登录、刷新失败。
- 生产观测里的 1037/1038 是 Gateway 请求层统计，不等于端到端 SLO。

## 9. 2026-12-13 追加诊断

用户随后确认 Mac 的离线来自关机。第 9 节的诊断事件不再用于追查 Mac 网络根因，但作为
四台常驻设备（`lemon_32t`、`lemon_hnsw`、`yhn`、`yhn2`）的异常掉线与预期维护重启区分
工具保留。它们不改变心跳间隔、认证、电源策略或控制连接。

### 9.1 现有日志缺口

- `relay.connected` 会记录控制连接建立。但 Gateway 正常关闭连接时，`_session` 捕获
  `IncompleteReadError` 后直接返回，不写任何会话结束事件。设备日志只能看到“连接过”，
  看不到“何时、为何结束”。
- 没有每会话心跳数、最后一次心跳距结束的时间、心跳发送间隔的最大缺口。
- 没有本地 readiness probe 的耗时和失败计数。慢 probe 在 #214 后不会再导致掉线，
  但无法从设备侧判断 runtime 是否迟迟不响应。
- 没有事件循环整体停摆的证据。主机休眠或进程挂起时，Relay 无法执行任何代码，只能
  在恢复后通过前后两次日志的墙钟时间差看出来。

### 9.2 新增的低成本事件（仅 Relay 侧）

- `relay.probe_slow`：单次 probe 超过 1 秒时记录 `seconds`、`ready`、`error`。正常
  本机 probe 在毫秒级，不会产生该事件。
- `relay.heartbeat_gap`：相邻两次心跳的墙钟间隔超过 `2 × interval` 时记录
  `gap_seconds`。进程被休眠、挂起或事件循环长时间停摆后，恢复时的第一次心跳会触发。
- `relay.session_closed`：每个控制会话结束时记录 `reason`、`welcomed`、
  `session_seconds`、`beats`、`last_beat_age_seconds`、`max_gap_seconds`、`probes`、
  `probe_failures`、`max_probe_ms`、`last_ready`、`last_error`。正常关闭、Gateway
  超时、网络异常和本地取消都会留下结束原因。

这些事件只包含设备名、数值、异常类型和本地 runtime 错误；不记录命令、输出、文件
内容、token 或凭据。

### 9.3 只读采集与关联方法

Mac 侧按 launchd 实际配置读取 Relay 的 stderr 日志：

```bash
launchctl list | grep -i rdr
launchctl print gui/$(id -u)/<label> | grep -iE 'program|stdout|stderr'
tail -n 300 <StandardErrorPath>
grep -E 'relay\.(connected|disconnected|session_closed|probe_slow|heartbeat_gap)' <log>
# 若 launchd 没有配置 StandardErrorPath，改读统一日志：
log show --last 24h --style compact --predicate 'process == "rdr-relay"' | tail -300
```

休眠与网络事件使用更宽的只读筛选，不修改电源策略：

```bash
pmset -g log | grep -iE 'Sleep|Wake|DarkWake|Power|Network' | tail -n 200
pmset -g assertions | grep -iE 'caffeinate|rdr|PreventUserIdleSystemSleep'
log show --last 24h --style compact \
  --predicate 'eventMessage CONTAINS[c] "sleep" OR eventMessage CONTAINS[c] "wake"' | tail -200
log show --last 24h --style compact \
  --predicate 'process == "configd" AND eventMessage CONTAINS[c] "network"' | tail -100
```

Relay 事件的 `at` 是 epoch 秒；Gateway `device_offline` 也带 `at`、`session_seconds`、
`last_seen_seconds` 和 `beats`。用 Gateway 的 offline 时刻减去 `last_seen_seconds`
得到最后一帧时间，再与 Mac 日志、`pmset` 和 `log show` 的同刻记录对齐。若
`relay.heartbeat_gap` 出现在 offline 前，指向主机休眠或事件循环停摆；若日志显示心跳
持续到 offline，而 Gateway 仍超时，指向网络路径或 Gateway 侧问题。

### 9.4 测试与构建

- `tests/test_relay_heartbeat.py` 扩展为同时断言 `relay.probe_slow`、
  `relay.heartbeat_gap` 和 `relay.session_closed` 的字段；通过可控墙钟跳变模拟
  3 秒事件循环停摆。该测试在本轮通过。
- 全量本地测试（忽略已知环境差异 `test_rdc_compat.py`）：
  `187 passed, 1 failed`。失败项为
  `tests/test_process.py::ProcessRuntimeTest::test_stalled_attachment_does_not_block_terminal`，
  单跑通过，属于高负载下的时序抖动，与本轮 Relay 改动无关；以 CI 四平台结果为准。

### 9.5 部署阻塞

- Gateway 主机从本机和一台已接入设备均返回 `Permission denied
  (publickey,password)`，无法读取 journal、部署新 wheel 或重启 Gateway。
- 本会话没有 macbook 的 SSH 或 RDR account 凭据；只能由当前持有 RDR 控制连接的一方
  执行只读采集或受控重启。
- 未部署、未重启任何生产进程，未修改电源策略。候选 wheel 与 SHA 记录在
  `.scratch/rdr-long-connection-recovery-20261213/dist/`，回滚沿用现有
  `deploy_gateway.sh` / `rollback_gateway.sh` 与设备脚本。

## 10. 四台常驻设备发布验收准备（2026-12-13 修正）

目标设备：`lemon_32t`、`lemon_hnsw`、`yhn`、`yhn2`。Gateway 使用同一制品。Mac 不在
本轮发布验收范围，只验收开机/登录/网络恢复后的自动接入与原设备身份复用。

### 10.1 候选制品

- 源码：`origin/main`，包含 #214 的心跳修复和 #215 的 Relay 诊断。
- wheel：`rdr_runtime-1.1.0rc3-py3-none-any.whl`，SHA256
  `c9caafbc9118cbc1adc957e7c0667cb01b27fe830ff3c90f2fa78067973ae0d1`。
- 版本字符串仍是 `1.1.0rc3`，与生产相同；部署和回滚必须按 SHA256 识别，不能只看版本号。
- 已核对 wheel 内的 `relay.py` 含 `relay.session_closed` / `heartbeat_gap` /
  `probe_slow`，`gateway.py` 含 `session_seconds`。

### 10.2 部署与回滚

- Gateway 沿用 `deploy_gateway.sh` / `rollback_gateway.sh`，部署前确认 unit 和
  `before-main-<commit>` 备份。
- Linux 设备沿用 `deploy_fleet_device.sh` / `rollback_fleet_device.sh`，逐台记录旧
  venv、unit、备份目录、当前 epoch 与 identity。不要覆盖旧 venv。
- 生产切换由主控或现有授权通路执行。本会话没有直接 SSH/RDR 凭据，不把自身 SSH 缺失
  当作全局阻塞，也不重复启动无意义的 Mac 实验。

### 10.3 发布验收

**A. 连接与掉线分类。** 读取 Gateway 的 `device_online` / `device_offline` /
`relay_sessions`，区分计划维护重启或关机与无计划异常掉线。每条异常掉线关联设备侧
`relay.session_closed`、`relay.heartbeat_gap`、`relay.probe_slow`。预期维护事件单独记录，
不混入异常掉线率。

**B. 长空闲首次请求。** 四台设备分别在做完准备后空闲至少 5 分钟和 30 分钟，再执行一条
无副作用 `start_process` + `read_process_output`。记录工具是否成功、`exit_code`、
`eof`、`start_ack_ms`、首次输出时延和端到端时延。

**C. 登录与 Token 续期。** 本地 `Account` 已用可控时钟覆盖 1/8/24 小时和并发过期。
真实 ChatGPT 侧的过期、刷新和重新登录需要受控观察；不修改 Auth0、账号绑定或 scope。

**D. 失败恢复。** 断连后按原 `execution_id` 与 epoch 查询。找到记录就继续使用；`not_found`
只表示查询时刻无记录；epoch 改变或有副作用命令不盲目重放。

**E. HC 端到端。** 用现有只读 `hc ls --json`、`hc get`、`hc read`，以及隔离的 `send`
和长任务 fixture，分别测原生 HC 与经 RDR 执行的耗时。记录工具成功、执行完成和端到端
时延三项，不用工具成功代替业务完成。已有基线：原生 `hc ls --json` 4.3 ms、`get`
1.7 ms、`read` 1.5 ms；`lemon_32t` 51 次 `start_process` p50 1202 ms、p95 1778 ms、
p99 4351 ms，48 次读取 p50 361 ms、p95 1830 ms；超过 5 分钟空闲 6/6 成功，超过 30 分钟
2/2 成功。

**F. 调用历史。** Gateway 新增 `--usage-history PATH`。启动时回载最近 1000 条，运行中
追加 JSONL，文件达到 2× 保留数时原子压缩；文件以 `0600` 创建。历史只记录工具名、设备、
时间、结果类别、耗时、字节数和 timings，不记录命令、输出、文件内容、token 或凭证。
`get_recent_tool_calls` 仍最多返回 100 条，`get_usage_stats` 的 `since` 改为保留历史的
最早时间。部署时在 Gateway unit 的 `ExecStart` 增加 `--usage-history <服务用户可写路径>`，
例如 `/var/lib/rdr-gateway/usage.jsonl`，并确认重启后历史仍可见。`reconnects` 仍是进程内
计数，不跨重启。HTTP 200 和工具调用成功都不等于业务执行完成。

### 10.4 指标口径

- 工具成功：MCP 调用返回非错误结果。
- 执行完成：Runtime 记录 `exit_code`、`eof` 和完整输出。
- 业务完成：目标任务实际达成，需要单独检查产物或副作用。
- 所有比例都带样本量；小样本不作为 SLO 或 99.9% 可用性证明。
