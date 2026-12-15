# RDR 数据通道启动确认 / 空闲失效结果（2026-12-12）

本文件记录脱密后的真实失败、隔离复现、修复和测试。真实设备/账号/部署细节不进入本文件。

## 1. 真实数据（脱敏）

**2026-12-13 用户事实修正。** Mac 的 48 次 offline / 45 次心跳 `TimeoutError` 已确认为
用户关机导致的预期离线，不是 RDR P0 稳定性故障。本节更早的 181 次 `start_process` /
22 次 offline 与空闲阶梯没有逐事件映射到关机，因此不再作为生产故障归因。本地真实链路
复现的“start 未送达 / 回复丢失 / fresh-channel 恢复”协议缺陷和对应修复仍然成立。

- 主设备 `list_devices` 为 online/ready；两次真实 `start_process` 返回
  `[offline] RDR connection closed / may have happened`；随后按原 `execution_id` + epoch
  查询均为 `[not_found]`。Gateway 未重启；另一台设备同时 start/read 正常。
- `get_recent_tool_calls limit=100` 的空闲间隔代理（不是 TCP 抓包）：
  `<30s` 34/34 成功；`30–90s` 6/6 成功；`>=90s` 0/4 成功（4/4 offline）。失败间隔约
  95.7/98.5/180.5/369.9s；失败耗时 147–300ms；随后同 execution_id 查询 not_found。
- 累计 181 次 `start_process`、22 次 offline；主设备 18 次 reconnect（含调试，非生产 SLO）。
  空闲间隔是代理指标，不能据此直接断言 NAT 或固定 90s 门限。
- 机制缺口（rc3）：control heartbeat 的独立 `probe()` 新建本地 client，不代表 Gateway
  缓存的 data client 可用；`RelayDevices.client` 的 `connected` 只看 reader task；
  `_reader_loop` 把 EOF/reset 汇总为 `connection.closed`；`relay.splice` 任一 pump 完成
  即关闭双方；缺少 data channel 活跃度、关闭端与原因证据。
- 同期 Gateway journal（脱敏）：三次 `tools/call:start_process` 的 HTTP 请求分别耗时约
  299940/285187/284357ms，均返回 HTTP 200；同一窗口没有相关主设备的
  `device_offline`/`device_not_ready`，control link session 未变。HTTP 200 隐藏了 tool
  级失败，约 5 分钟等待结束于 client/edge 关闭，符合 data-channel RPC 无界等待，而不是
  control link 丢失。这与 #207 的 send/queue deadline + drop/redial 修复方向一致。
- 隔离 canary（Gateway+Relay+Runtime，非生产入口）：rc3/main af62fde/#207 均 100/100
  start+read、文件、terminal、relay-restart exact-once；这些是 loopback 样本，不是生产
  延迟或 99.9% 统计。fleet 已部署 #208 delta（main f0518e1 的 rdr tree 与 10ab85e 一致；
  wheel SHA256 `a8231e00…`；5/5 设备 online/ready；gateway 重启后 0 offline；回滚备份
  保留）。本会话未执行部署。
- #208 delta canary 空闲阶梯（loopback，脱敏）：warm/90/120/300s 均
  `start_confirmed=true`、`recovered=false`，输出正确、exited 0；空闲后 `connect_ms`
  41–42ms（只读 liveness probe），`start_ack_ms` 43–45ms，`tool_total_ms` 127–129ms；
  未触发 recovery 或 blind retry。这是 canary 样本，不是生产延迟。
- 一台生产设备（脱敏）的 device-local 空闲阶梯（独立 SDK 连接，脱敏）：warm 23.4ms、90s 17.1ms、
  120s 20.0ms、300s 16.1ms，每步输出正确、state exited、exit_code 0。它只证明 Runtime
  在空闲后仍可执行；Gateway data-channel liveness 的证据仍是上面的 delta canary。
- 部署后真实 ChatGPT HTTP 轨迹（fleet 提供，脱敏）：`list_devices` 200、`start_process`
  200（约 2370ms）、`read_process_output` 200，UA `openai-mcp/1.0.0`；Gateway 不记录
  tool result 或 device 参数，且重启后尚未见 `tools/list`，所以 48 工具发现与本次启动的
  设备/结果仍未确认。不能把这几个 HTTP 200 当作启动成功或 48 工具已发现的证据。

## 2. 本地真实链路复现（Gateway + Relay + Runtime）

在隔离 Gateway fixture 中让 control link 保持 online/ready，只对 data channel 注入故障，
记录工具结果、fresh-channel get_process 和 side-effect marker。

| 场景 | 修复前 start | control | 同 id/epoch get_process | marker |
|---|---|---|---|---|
| data channel 在 start 请求送达前黑障/关闭 | `[offline] connection closed / may have happened` | online/ready | `not_found` | 不存在 |
| start 请求已送达、回复丢失 | `[offline] connection closed / may have happened` | online/ready | `found`（running/exited） | 只写一次 |

第一行与真实失败的顺序一致：Ready 只是 control presence；data channel 未把 start 请求送达
Runtime 时，start 没有登记，查询为 not_found，且不会有副作用。

## 3. 修复语义

- `start_process` 在 `connection_closed`/`timeout` 后：
  - 丢弃失败的 data client；
  - 在有界窗口内通过**新的 data channel** 做只读 `get_process(execution_id, epoch)`；
  - 找到 → 返回 `start_confirmed: true, recovered: true`，附 runtime record；输出需用
    `read_process_output` 另行读取；
  - not_found → 报告查询时刻无 runtime record；later dispatch 仍可能出现，不能据此判定
    未执行；不自动重发；
  - stale/epoch change → 明确 stale；不重放；
  - 任何结果都不自动重发 `process.start`，保留 at-most-once 与 epoch fencing。
- Gateway 缓存的 data client 增加空闲 liveness：idle 超过阈值（默认 60s，可用
  `RDR_DATA_LIVENESS_IDLE_SECONDS` 调整）时，在同一 channel 做 `get_identity` probe
  （默认 2s，可用 `RDR_DATA_LIVENESS_TIMEOUT_SECONDS` 调整）；失败则 drop/redial，再发
  本次工具请求。该 probe 只读，不重放业务命令。
- TCP keepalive 实际参数：Linux `TCP_KEEPIDLE=60`；Darwin `TCP_KEEPALIVE=60`（本次补充）；
  `SO_KEEPALIVE=1`，可用的 `TCP_KEEPINTVL=15`、`TCP_KEEPCNT=4`。Gateway 接受的
  control/data agent socket 和 Relay 的 `_open_gateway`（control 与每个 data channel 的
  remote）调用 `enable_keepalive`；relay→runtime 的 localhost socket 不设为 WAN 路径。
  不假设 OS 默认 keepalive 能覆盖 90s 级空闲。

## 4. 本地故障注入 / 测试

- `tests/test_data_channel_fault.py::DataLivenessTest::test_idle_cached_channel_is_probed_and_redialed`
  - 先建立 cached data client，再让第一条 data 连接黑障（不持续探测，避免抹平 idle）；
  - 空闲超过 liveness 阈值后下一次 `start_process`：probe 超时、drop/redial，start 成功；
  - control 保持 online/ready，marker 只写一次。
- `tests/test_start_recovery.py` 新增：
  - `test_connection_closed_recovers_committed_start`：fresh-channel recovery 返回 record，
    `recovered=true`，原 start 只调用一次，probe 不重发 start；
  - `test_connection_closed_not_found_is_query_time_only`：错误明确包含
    “query time” 与 “does not prove the start was not executed”，不重发；
  - `test_connection_closed_epoch_change_is_stale`：epoch 变化返回 `[stale]`，不重放。
- `tests/test_data_channel_fault.py::StartFaultTest`：Gateway 级 start 前置/后置断连；
  前置断连返回 query-time no record 且显式不判定未执行，随后显式同 id+epoch 重试只执行一次；
  后置断连返回 `recovered: true`，marker 只写一次。
- `tests/test_gateway.py::RegistryTest::test_idle_liveness_skips_borrowed_client` 与
  `test_idle_liveness_failure_closes_failed_client_once`：借出中的 client 不被 probe；
  probe 失败只 close 一次。
- 既有 `test_data_channel_fault` 的 FIN/blackhole/并发 in-flight/大文件写入测试继续通过。
- 全量测试：Python 3.10 与 3.12（source 与安装 wheel，`RDR_EXPECT_INSTALLED=1`）均
  192 passed / 7 skipped / 9 subtests；core-only wheel venv（无 `[mcp]`）144 passed /
  55 skipped。CI 四平台结果为准。
- 构建门禁：`test_start_recovery.py` 对 `rdr.mcp_tools` 的导入改为 optional-extra 保护；
  core-only wheel venv（无 `[mcp]`）可收集并跳过 MCP 测试，完整 `[mcp,system]` 环境
  仍全量运行。

## 5. RDC 行为对照（脱敏）

- RDC 设备端 `get_usage_stats`：主设备 74 天、8119 次 local tool calls、8114 successful /
  5 failed（99.938%）。这是 RDC 设备端分母，不含所有云端失败，不能与 RDR Gateway 直接比较。
- RDR #208：当前 40 次 `start_process` + 39 次 `read_process_output`，0 failure；五台设备
  实际 start/read `exit_code=0`（小样本，不是 SLO）。
- 同设备、同命令 A/B（主控执行）：`printf PARITY_BEGIN; sleep 4; printf PARITY_END`。
  RDR：`start_confirmed`、cursor 恢复、`exit_code=0`；RDC：PID、`read_process_output`、
  `exit_code=0`。两条路径均成功；不据此宣称 RDR 在所有行为上等于 RDC。
- RDC 公开契约：3s 内返回 PID 或 call_id；支持 `get_tool_result`、输出读取、提示符检测与
  历史。官方 Launcher beta FAQ 说明登录后自动启动/复用设备身份；自动更新可能中断工作；
  延迟网络启动可能需要手动 Restart；不保证 pre-login 或无中断更新。offline FAQ 说明暂时
  网络中断数分钟内自动重连；Mac runtime 保持唤醒。
- 优先级与分类：
  1. transient 断连/失效缓存/超时/same id+epoch 恢复：#208 已实现并有 canary 故障注入与
     A/B 证据；没有可复现缺陷，不再加 retry/命令/Runtime 重写；主设备 100 次与断连注入
     仍是验收。
  2. 真实 HC 并发、长任务可完成性、跨会话继续读取、异常可诊断性：当前五设备 start/read
     exit0、两台设备 device-local 100/100；真实 HC 并发/长任务/跨会话列为验收与可观测性，
     不先改 Runtime。
  3. tool-level 统计分母/错误分类/三段链路关联：RDC 的 99.938% 与 RDR 40/39/0 分母不同；
     Gateway request ↔ Relay channel ↔ Runtime registration 的关闭端/原因和 tool result
     仍缺；列为可观测性验收，不在无复现缺陷时新增协议、命令或扩大压测。
- 非目标（RDC 也未承诺，不纳入当前 P0 架构目标）：Runtime 重启后的自动恢复、无中断自动
  更新、HA、多 gateway。RDR 仍为默认；RDC 仅在必要 fallback，复用历史数据和少量成对样本。
  版本/启动/休眠恢复由 fleet worker t250 负责。

## 6. 验收与遗留

- 本地已证实：control presence 与 data channel 健康分离；未送达的 start 为 not_found 且无
  side effect；已送达但回复丢失的 start 可恢复；有界 liveness/recovery 不重放。
- 已通过：同设备同命令 A/B（start/read/exit0）；#208 delta canary 的空闲 90/120/300s
  首次 start（start_confirmed、无 recovery/retry）；该生产设备 device-local 空闲阶梯。
- 真实主设备验收（fleet worker）：连续 100 次无副作用短命令无未知执行结果；断连注入
  前后同 `execution_id`+epoch 不重复启动、已提交可恢复、未提交有查询时刻确定语义（无记录，
  不判定未执行）。记录实际失败数/样本量。100/100 不作为 99.9% 统计证明。
- 未验证：真实空闲阶梯的 TCP 抓包/关闭端和固定 90s 假设；真实 ChatGPT 的 48 工具发现与
  主设备 tool-level 结果；RDC fallback 的真实演练。部署/切换由 fleet worker 负责；本会话
  不切现网、不新增 observer。
