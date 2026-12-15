# RDR 性能 / 可靠性专项结果（2026-12-11）

本文件只记录脱密后的现场观察、隔离故障注入、实现和本地基准。仓库外不写真实
hostname、账号、token、原始日志或私有拓扑。

## 1. 现场证据（rc3，脱敏）

| 项 | 结果 |
|---|---|
| Adapter 累计调用 | 46 `start_process`（9 offline、1 cancelled）；34 `read_process_output`（1 offline）；8 reconnects |
| reconnect 语义 | `gateway.py RelayDevices.client` 的 reconnect 是数据通道重建，不是控制连接重建 |
| 控制连接 | 两台 Linux 设备的 `connected_since` 与 Runtime epoch 跨约 5 小时未变化；`channels` 均为 1 |
| 数据 socket | device-A `ss -tinp` 显示同一 `rdr-relay` PID 到当前 Gateway Relay 端口有 9 个 ESTAB；多个 `lastsnd` 约 5 小时；活跃连接有 `retrans:0/7` |
| 失败延迟 | 157–301ms 快速 offline；另有约 284–300s 长等待 |
| 本轮失败 | 两台设备各一次 `start_process` `connection closed`；原 `execution_id`/epoch 的 `get_process` 为 `not_found`；同 id/epoch 重试成功（仅只读诊断命令） |
| 网络探针 | 设备 A/B 到 VPS-A/B 的 ping 平均 RTT 135.8–207.9ms、0 丢包；TCP443 各 15–16/16；当前 VPS-B Relay 端口两台 16/16。短时探针不能证明历史中断与网络因果 |
| Gateway journal | 本机到 Gateway SSH 未成功、Mac 离线，未取得 journal；不能关联 TCP 重传、控制/数据通道断开与 RPC 失败。**阻塞项**，不宣称根因 |

解释边界：9 个 ESTAB 与 `lastsnd` 约 5 小时提示旧数据连接残留/半开和清理延迟，但
现有证据不能证明网络是根因；`not_found` 不能证明未执行；同 id/epoch 重试成功只说明
该次只读调用可恢复，不构成对副作用调用的自动重放授权。

## 2. 隔离故障注入

| 测试 | 结果 |
|---|---|
| `tests/test_data_channel_fault.py::test_blackhole_times_out_keeps_control_and_recovers` | data-only blackhole：`get_process` 在 0.5s 测试 deadline 内返回 `[timeout]`；控制链仍 `online/ready`；解除 blackhole 后 redial 成功；marker 只写一次 |
| `tests/test_data_channel_fault.py::test_data_fin_recovers_without_duplicate_side_effect` | data-only FIN：调用 `[offline]`，下一次 redial 恢复；marker 只写一次 |
| `tests/test_data_channel_fault.py::test_concurrent_inflight_reads_fail_bounded_and_recover` | 两条 in-flight `read_process_output` 同时挂起时 blackhole：两者都在 2s 内以 `[timeout]`/`[offline]` 失败；控制链 `online/ready`；解除后 redial 成功；marker 只写一次 |
| `tests/test_rpc_deadline.py::test_pending_rpc_times_out_instead_of_hanging` | 对端只完成 auth、不回复 RPC：0.2s deadline 返回 `timeout`，不挂起 |
| `tests/test_rpc_deadline.py::test_send_deadline_covers_blocked_drain` | 对端停止读取后发送 8MiB frame：0.2s send deadline 返回 `timeout`；`close` 也不挂起 |
| `tests/test_rpc_deadline.py::test_concurrent_send_lock_wait_is_bounded` | 一个 send 占住 writer lock：并发 send 的锁等待也被同一 deadline 截断 |
| `tests/test_rpc_deadline.py::test_close_bounds_wait_closed` | `writer.wait_closed()` 不返回：`close` 在 `_CLOSE_TIMEOUT` 后 abort transport 并返回 |
| `tests/test_rpc_deadline.py::test_enable_keepalive_sets_socket_options` | `SO_KEEPALIVE=1`，`TCP_KEEPIDLE=60`（平台支持时） |
| `tests/test_data_channel_fault.py::test_large_write_send_times_out_and_recovers` | data blackhole 停止读取时，3MiB `write_file` 以 `[timeout]` 返回（<5s）；控制链健康；解除后 redial 写入成功 |
| `tests/test_start_recovery.py::test_first_output_excludes_start_ack_and_connect` | `first_output_total_ms == connect_ms + start_ack_ms + first_output_ms`；首输出来自 start ACK 之后，不含 ACK/connect |
| `tests/test_start_recovery.py::test_confirmed_start_survives_close_failure` | `devices.drop`/close 抛错时，已确认的 `start_confirmed` 与 `process` record 仍返回；不因关闭失败改写启动语义 |

未做：真实公网 FIN/RST、blackhole 和跨 NAT 注入；`hc` workload 的完整 1/5/20 对照见第 5 节。

## 3. 实现（仅已证缺口）

### 3.1 start_process 并行读与 2-RTT 路径

- `start_process` 的 stdout/stderr 原来串行读取：start ACK → stdout → stderr，共 3 个请求、
  3 个串行往返。现在两条流并发读取：仍是 3 个请求，但只有 2 个往返（start ACK + 一次并行
  读取往返）。`stdout`/`stderr` 仍各自返回 `next`/`eof`/state，`start_confirmed`、
  `wait_seconds=0`、断连恢复和 epoch 语义保持不变。
- 新增 `timings`（结果与 `get_recent_tool_calls`）：
  - `connect_ms`：获取/重连 client（含握手）的耗时；
  - `start_ack_ms`：工作开始到 start ACK；
  - `stdout_ms` / `stderr_ms`：两条并发读各自的耗时；
  - `first_output_ms`：start ACK 到首个带数据的读取完成（不含 connect）；
  - `first_output_total_ms`：含 connect 的首输出；
  - `tool_ms` / `tool_total_ms`：工作本身 / 含 connect 的工具返回。
  - `_first_output_ms`（usage）改用 `first_output_total_ms`。
  - `wait_seconds=0` 且两条流都没有立即拿到数据时，`first_output_ms` 为 null：工具没有等首输出，
    不能用它推断进程没有输出。
- 读失败时仍返回已确认的 `process` record 和 `output_errors`；offline/timeout 时 drop 当前 client，
  下一次调用重建。不把“未返回”误报为已启动，不自动重放。

### 3.2 有界 RPC deadline

- `client.py` 增加 `RDR_RPC_TIMEOUT_SECONDS`（默认 60s）和 `_wait_frame`：
  - `_call` 的 RPC 等待有 deadline；
  - `_send` 的 writer lock + `drain()` 也有同一 deadline；超时 abort transport，避免半帧
    连接被复用；
  - identity、cancel、terminal open/attach/detach、文件下载逐帧、上传 ready/done 均有界；
  - 长命令 `exec` 不使用该 deadline，保持原有长任务语义。只限制 frame 写入/等待，不限制
    命令运行时长。
- deadline 到期返回 `RDRClientError(code="timeout")`。
- `terminal.read` 保持长等待，由连接关闭广播唤醒；`file.get`/`file.put` 的每帧等待有界，
  下载超时保留 `.rdr-part` 供 resume。
- `close()` 对 reader task 取消和 `writer.wait_closed()` 都有界（`_CLOSE_TIMEOUT=5s`）；
  超时 abort transport 并返回。close/drop 失败被 suppress，不会改写已确认的 start 结果。
- MCP tools 在 `offline` **或** `timeout` 时 drop 当前设备 client，下一次调用重建数据通道。
- `start_process` 把 `timeout` 与 `connection_closed` 一样视为“未确认、可能已发生”，保留原
  `execution_id`/epoch；提示中明确“记录仍保留时同 id+epoch 幂等”“当前查询找不到不等于未执行”
  “跨 provider fallback 只在有确证未提交/未执行时安全”。

### 3.3 半开连接回收

- `protocol.enable_keepalive` 设置 `SO_KEEPALIVE`，Linux/macOS 支持时设置
  `TCP_KEEPIDLE=60`、`TCP_KEEPINTVL=15`、`TCP_KEEPCNT=4`。
- Relay 到 Gateway 的 control TLS 连接和 Gateway 接受的 agent 连接启用；数据 socket 的回收
  由 RPC deadline + drop/redial 保证。
- 不设置应用层 idle timeout，避免打断合法长任务/长时间无输出的 PTY。

### 3.4 登录 shell 环境缓存（opt-in）

- `RDR_LOGIN_SHELL_CACHE=1` 时，首次用 `bash -lc` 捕获 exported env，之后用 `bash -c`；
  默认仍为 `bash -lc`，不改变现有调用方语义。该缓存只作用于非 PTY 的 `spawn_shell` 路径
  （`start_process`/`exec`）；PTY terminal 仍走原有 spawn 语义。
- `exec` 的 per-command `env` 作为覆盖层叠加在缓存环境上（不是替换）；缓存不可用时回退
  `bash -lc` 并使用 `os.environ` + 覆盖层。
- profile 只在首次 probe 时执行一次；之后某条命令的 per-command env 不会再参与 profile
  初始化（opt-in 语义差异，已注明）。
- 保留 PATH/env；不保留 profile 定义的 alias/function（已注明）。
- `tests/test_login_shell_cache.py` 验证：
  - exported var 与 PATH 命令解析；
  - 并发首次初始化两条命令都拿到 profile env；
  - 单次调用传入的 `env` 覆盖缓存值；
  - `exec` 通过 `run_exec` 同时保留 profile env 与 per-command env；
  - probe 失败时回退 `bash -lc` 且 per-command env 不丢失；
  - 未 export 的 profile 变量在缓存模式下不可见（与默认 `bash -lc` 的差异已记录）。
- 并发首次初始化实测（profile 额外 `sleep 0.4`）：1/5/20 并发命令 wall 409.9 / 416.1 / 432.6ms，
  分别发起 1/5/20 次 probe。probe 并发执行，未观察到串行排队瓶颈；本轮不做额外并发调度。

## 4. 受控 RTT 对照（start_process 3 串行往返 → 2 往返）

同一主机、同一 runtime/adapter，`DelayProxy` 在 loopback 上加入可控单程延迟
（RTT=0/150/250ms，单程为一半）。DelayProxy 给每个 chunk 记录 `ready_at`，按顺序写出；
独立的 response chunk 仍可流水线到达，不会被 proxy 自身串行化。50 samples；样本不足 100，
不报 p99。

- `first`：`start_process(wait_seconds=2)`，两条实现都在 start 内等到首输出，输出消费方式
  相同，差异只来自 start ACK 后的串行/并行读。
- `short.start`：`start_process(wait_seconds=0)` 的启动路径耗时。

| RTT (ms) | 场景 | 基线 rc3 p50 / p95 (ms) | 候选 p50 / p95 (ms) | 基线-候选 p50 (ms) |
|---:|---|---:|---:|---:|
| 0 | first | 419.3 / 435.9 | 420.0 / 435.8 | -0.8 |
| 150 | first | 718.4 / 738.4 | 569.1 / 586.0 | 149.3 |
| 250 | first | 926.3 / 947.3 | 671.2 / 691.6 | 255.1 |
| 0 | short.start | 6.6 / 8.5 | 6.6 / 7.4 | 0.0 |
| 150 | short.start | 462.1 / 465.6 | 310.7 / 314.7 | 151.4 |
| 250 | short.start | 763.5 / 766.4 | 511.2 / 514.6 | 252.3 |

候选 `timings`（p50，ms）：

| RTT | 场景 | connect | start_ack | stdout | stderr | first_output | first_output_total | tool |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 0 | first | 0 | 1 | 412 | 0 | 412 | 413 | 414 |
| 150 | first | 0 | 152 | 410 | 151 | 410 | 562 | 563 |
| 250 | first | 0 | 252 | 412 | 251 | 412 | 665 | 665 |
| 0 | short | 0 | 1 | 0 | 0 | null | null | 2 |
| 150 | short | 0 | 152 | 151 | 151 | null | null | 304 |
| 250 | short | 0 | 253 | 251 | 251 | null | null | 505 |

结论：150/250ms 下 `first` 和 `short.start` 都只省约 1 个 RTT（149–255ms）；0 下无差异。
请求数仍是 3 个；变化是 3 个串行往返 → 2 个往返。`first` 的 stdout 在 150/250 下仍主要是
进程启动约 410ms；基线多出的 150/250ms 正是被串行化的最后一次 stderr 读。没有证据支持
再合并 start 响应；合并会引入协议版本协商和旧 runtime 兼容分支，本轮不做。

`short.total`（wait=0 后读到 EOF）p50：0ms 候选 421.2 / 基线 419.1；150ms 候选 729.3 /
基线 620.4；250ms 候选 769.5 / 基线 1021.4。该指标有相位效应：候选更早返回 start，后续
read 可能在进程输出前进入等待，并多一次 EOF 确认；基线较慢的 start 可能让第一次后续 read
同时拿到输出和 EOF。因此 `short.total` 不作为 3→2 的收益指标；真实调用若在 start 等输出
（`wait_seconds>0`），收益见 `first`。

## 5. HC workload 性能（同一原生 `hc` 命令）

测量口径：同一主机、同一 `hc` server（0.1.23，运行中 43 个既有 terminal）、同一临时 cwd；
每条命令是一个本地 echo fixture（`ready` / `answer:<input>`），不包含模型推理。`hc` 命令通过
RDR `start_process` 执行，输出从 start 返回的 `stdout.next` 继续消费，不再从 cursor 0 重读。
基线为 rc3（`1e1983a`），候选为本 PR；N=1/5 用 5 reps，N=20 用 3 reps；样本不足 100 不报
p99。`calls` 是每轮 MCP tool 调用总数（含 cleanup 的 `kill`/`rm`）；`starts`/`reads` 是
`start_process`/`read_process_output` 次数。runtime 往返数按 `3*starts + reads`（基线）和
`2*starts + reads`（候选）估算，未把 MCP 传输本身计入。

RTT/HC 数据采集于最后的 `_send`/`close` 有界化提交之前；该提交只在正常发送外加 deadline
包装，不改变未阻塞的正常路径。按要求未重跑已有 benchmark。

| N | 模式 | n | wall p50 / p95 (ms) | calls | starts | reads | 失败 |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | baseline rc3 | 5 | 5334.8 / 5470.5 | 30 | 10 | 20 | 0/5 |
| 5 | baseline rc3 | 5 | 21741.3 / 21810.6 | 138 | 46 | 92 | 0/5 |
| 20 | baseline rc3 | 3 | 81687 / 82390 | 543 | 181 | 362 | 0/3 |
| 1 | candidate | 5 | 5391 / 5503 | 30 | 10 | 20 | 0/5 |
| 5 | candidate | 5 | 21829 / 22453 | 138 | 46 | 92 | 0/5 |
| 20 | candidate | 3 | 84938 / 85010 | 543 | 181 | 362 | 0/3 |
| 1 | candidate + cache | 5 | 1982 / 2403 | 22 | 10 | 12 | 0/5 |
| 5 | candidate + cache | 5 | 3199 / 3409 | 102 | 46 | 56 | 0/5 |
| 20 | candidate + cache | 3 | 7714 / 8127 | 402 | 181 | 221 | 0/3 |
| 1 | native `hc` | 5 | 1052 / 1058 | - | - | - | 0/5 |
| 5 | native `hc` | 5 | 1956 / 1976 | - | - | - | 0/5 |
| 20 | native `hc` | 3 | 5248 / 5248 | - | - | - | 0/3 |

cache 是这组本地 workload 的主要收益：N=1/5/20 的 wall p50 从 5334.8/21741.3/81687ms
降到 1982/3199/7714ms（约 -63%/-85%/-91%）；calls 30/138/543 → 22/102/402，
reads 20/92/362 → 12/56/221。cache 的首次 probe（约 410ms）只计入每个 benchmark 进程的
第一轮；p50 为 warm 轮次。

默认（不启用 cache）的候选与基线：N=1/5 在 1% 内；N=20 本轮 84938 vs 81687ms（+4%）。
重复基线测量（`baseline-20b`，同 baseline、N=20、后跑）p50/p95 为 82583/84526ms；两次
基线 p50 为 81687/82583ms，候选 84938ms 比基线高约 2.8–3.9%，与基线 p95（82390/84526ms）
接近，无法区分是运行顺序/环境漂移还是候选的小开销。因此本轮不宣称 HC 默认模式有收益；
受控 RTT 的 0ms 对照也没有该差异。native 是同一 workload 不经 RDR 的 floor：1.05/1.96/5.25s。

解释：本地 RTT 接近 0，`start_process` 的 1-RTT 收益相对每条命令的 login shell 启动成本很小；
这组表主要验证 cache 的收益和调用数。cache 行为 opt-in；`native` 是同一 workload 不经 RDR
的直接对照。所有轮次完成即视为该 workload 的样本成功；任一 `hc` 命令失败会使该轮中止，不会
计入 wall。`calls` 含 cleanup 的 `kill`/`rm`；`starts`/`reads` 是 runtime 请求数，round trips
按 `3*starts+reads`（基线）/ `2*starts+reads`（候选）换算。按此换算，N=1/5/20 的 runtime
往返数基线为 50/230/905，候选为 40/184/724（各少 20%）；本地 wall 基本不变，收益在受控
RTT 下才可见（第 4 节）。

## 6. 结论与剩余

- 已证实并可复现：半开/黑洞数据通道会让 pending RPC 挂起；有界 deadline + drop/redial 能
  在保留原 execution_id/epoch 的前提下恢复，控制链不受影响；data-only FIN 后可 redial，marker
  不重复。
- 已证实：同一 blackhole 下，`_send` 的 drain/lock 等待和 `close()` 的 `wait_closed()` 也会
  无界；现在分别由 send deadline 和 close deadline 截断，超时 abort transport；大文件写入
  在 0.2s 测试 deadline 内返回 `[timeout]`。close/drop 失败不影响已确认的 start 结果。
- 已证实：受控 150/250ms RTT 下，`start_process` 并行读把 start 路径从 3 个串行往返降到
  2 个，省约 1 个 RTT；0ms 下无差异。未合并 start 响应，旧 runtime 协议不变。
- 已证实（本地）：login shell cache 为 opt-in；exported env/PATH 保留，per-command env 覆盖；
  并发首次初始化 probe 并发执行，20 并发 wall 432.6ms；未 export 的 profile 变量不保留。
- 已证实（本地 workload）：cache 下 HC N=1/5/20 的 wall p50 为 1982/3199/7714ms，对比基线
  5334.8/21741.3/81687ms；默认候选与基线在 N=1/5 相差 1% 内，N=20 的 +4% 见第 5 节。
- 未证实：真实公网 RTT、真实 ChatGPT 性能、长任务 deadline 的真实边界；现场 9 个 ESTAB 的
  具体成因、两次真实中断的最先断开链路、网络是否是根因。缺 Gateway/Relay journal 与同调用
  关联，保持阻塞，不切 Gateway。
- 未验收：真实设备上的 HC 1/5/20（本轮是本地 runtime + 本地 hc server）、host-A/host-B 接入、
  hc agent 跨会话恢复。
- 未新增 MCP 工具/命令/协议；未改变现有调用方；未改现网。

## 7. 2026-12-13 真实只读 HC 样本

主控通过真实 RDR 在 `t26d` 上执行只读 HC 操作。HC 输出只统计 bytes，不打印内容。

### 7.1 R4 调用间隔代理

`lemon_hnsw` 距最近 100 条可见历史中该设备上次调用约 123 分钟。这是调用间隔代理，不是
TCP idle，也不是长空闲首次请求的证明。

- `execution_id=rdr-r4-idle-hnsw-20261213`，epoch 不变，退出码 0，`eof=true`。
- `connect_ms=1526`、`start_ack_ms=1088`、`first_output_total_ms=3105`、
  `tool_total_ms=3106`。
- 单样本。没有覆盖 5 分钟/30 分钟空闲阶梯，也没有长期结论。

### 7.2 R7 单次真实 ls/get/read

本地 HC：

| 操作 | 本地耗时 |
|---|---:|
| `ls` | 4.48 ms |
| `get` | 2.23 ms |
| `read` | 2.21 ms |

三次独立 RDR 工具调用：

| 调用 | `tool_total_ms` | 端到端墙钟 |
|---|---:|---:|
| 1 | 1092 | 3535 ms |
| 2 | 1088 | 3324 ms |
| 3 | 1157 | 3830 ms |
| 合计 | 3337 | 10689 ms |

一次 `start_process` 内批量执行三个操作：`tool_total_ms=1197`，墙钟 4086 ms，退出码 0，
`eof=true`。

- 单次调用固定成本（连接、跨边界往返、shell/启动）远大于 HC 本地执行。
- 批量把三次 `tool_total` 从 3337 ms 降到 1197 ms，但墙钟口径不同，不能直接当作
  长期收益；批量仍包含 shell/启动。
- 这是单个真实样本，不是稳态或长期 SLO。优化目标应先减少已有调用的网络往返与 shell
  启动成本，不新增工具、不改变 HC 事实源。

## 8. 2026-12-13 登录环境复用（Runtime 执行优化，opt-in）

短命令的固定开销主要不是 MCP/Relay，而是每条命令都启动一次 `bash -lc` 并重新执行
profile。实际设备对比显示：登录 shell 能解析 profile 定义的 `iscc` / `pro_cc` 函数，
而只采集导出环境的 `bash -c` 缺失这两个函数，会破坏常用 Agent 启动命令。因此默认保持
fresh login shell；只有显式 `RDR_LOGIN_SHELL_CACHE=1` 才启用缓存和启动预热。

### 8.1 同口径前后对照

`rdr_perf.py --scenario first --samples 10`，本机真实 RDRServer + stdio MCP：

| 配置 | start p50 | tool_total p50 | stdout p50 |
|---|---:|---:|---:|
| 默认（fresh `bash -lc`） | 416.83 ms | 411 ms | 409 ms |
| `RDR_LOGIN_SHELL_CACHE=1`（opt-in 缓存） | 6.74 ms | 2 ms | 0 ms |

opt-in 缓存把短命令的 shell 固定成本从约 417 ms 降到约 7 ms。默认没有这个收益，但保留
profile 函数、alias、动态环境和非导出变量。缓存表的稳态是预热后；benchmark 直接构造
`RDRServer`，没有走 `run_server` 的启动预热，所以 `short`/`long` 的第一次样本仍有约
407–440 ms 的 probe。生产 `run_server` 在 `=1` 时启动预热，`warm_login_env` 只探测一次。

### 8.2 长命令与首段输出

- `short`：opt-in 时 start p50 6.5 ms，total p50 11.4 ms；首次冷样本约 407–426 ms（probe）。
- `long`（`seq 1 200000`，约 1 MiB）：5/5 读满 1,048,576 字节，read p50 108.7 ms，
  start p50 8.9 ms（opt-in 预热后）。首段输出、cursor 和 EOF 契约不变。
- 隔离 fixture：`test_login_shell_cache`、`test_process`、`test_start_recovery`、
  `test_start_registration`、`test_runtime` 覆盖短命令、长命令、取消、重复提交、恢复和
  epoch/游标。

### 8.3 语义边界

- 默认保留 `/bin/bash -lc` 的完整登录 shell：profile 函数（如 `iscc`、`pro_cc`）、
  alias、动态导出环境和非导出变量都可用；`cwd` 和每次调用的 `env` 覆盖不变。
- 显式 `RDR_LOGIN_SHELL_CACHE=1` 时，缓存保留导出环境/PATH、调用方 `cwd` 和每次调用的
  `env` 覆盖；不重放非导出局部变量、alias 和非导出函数。依赖这些的命令不得启用缓存。
- probe 失败时回退到 `bash -lc`，不阻断命令。
- 不解析任意命令字符串，不注入 shell 函数来伪造兼容；`start_process` 的显式 `shell`
  路径不变。
- 真实 HC 的 1.09 s/tool 还包含网络、Relay、MCP 和命令本身；本次只证明 shell 固定成本
  的下降，不把本地比例外推到生产端到端。

### 8.4 制品与分步发布

- 修复合入后从 `main` 重新构建 `rdr_runtime-1.1.0rc3-py3-none-any.whl`，部署前按实际
  SHA 核对。旧默认开启缓存制品不得投产。
- 变更只在 Runtime。默认行为与 `10ab85e` 相同（fresh login shell），因此默认部署不改变
  profile/functions 语义；需要缓存的设备显式设置 `RDR_LOGIN_SHELL_CACHE=1` 并先验证
  `iscc`/`pro_cc` 等命令不依赖被缓存掉的 profile 状态。
- Gateway 保持当前 R8 制品，Relay 保持 `334e96b`；不需要为 shell 语义重启它们。
- 分步步骤（主控执行）：
  1. 每台先记录 Runtime PID、启动时间、epoch、活动进程/terminal；Runtime 重启会终止
     它们并改变 epoch。
  2. 创建新 venv，安装 wheel，确认 `rdr-server --help` 和 `import rdr`。
  3. 备份 Runtime unit，只把 Runtime unit 的 venv 路径改为新 venv；只重启 Runtime，
     Relay 不动。
  4. 默认验收：`type -t iscc`、`type -t pro_cc` 为 `function`（不输出函数体），导出环境
     和 HC 只读操作正常；再按需设置 `RDR_LOGIN_SHELL_CACHE=1` 复测。
  5. 先一台，通过后再其余三台。
- 回滚：恢复 Runtime unit 到 `venv-main-10ab85e`，只重启 Runtime；epoch 会再次改变，
  活动进程/terminal 按设计终止。Relay 和 Gateway 不受影响。
- 本会话不部署；真实 HC 端到端收益由主控在分步发布后按同口径复测。
