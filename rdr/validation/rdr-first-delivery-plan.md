# RDR First / RDC Fallback 交付计划（2026-12-11）

基线：`origin/main` `5e9c1d5`。本文件是可审查的研发方案 / Taskbook；逐项证据记录在
[`rdr-first-results.md`](rdr-first-results.md)。控件与私有部署细节不进入本文件。

## 1. 目标与边界

默认研发控制链路改为 RDR，保留 RDC 安装和授权。对有副作用的调用，只在 RDR 缺少该能力，
或有证据表明该次调用未提交到 Runtime 时使用 RDC fallback。执行状态不确定时，按原设备、
`execution_id` 与 epoch 查询。单次 `not_found` 不能证明调用未执行。

33 项 RDC MCP 工具契约是逐项兼容基线。每项记录已覆盖、待实现或不适用，并附上证据。
真实客户端 workflow 是验收方式，优先图片、文件、hc 控制、账号身份与调用恢复。完整矩阵见
[`rdc-33-tool-matrix.md`](rdc-33-tool-matrix.md)。

| workflow | 内容 | 验收 |
|---|---|---|
| A | ChatGPT / Chief 经 RDR 在真实设备执行 `hc ls/get/read/send/run/wait/label`，覆盖现有 wrapper、login shell、cwd、PATH、UTF-8、退出码、长输出、长任务、跨会话恢复 | 完整跑一次可清理的真实 agent 调度闭环 |
| B | repo / 线上诊断与交付：git/worktree、编译/测试、日志分页、部署探针、to-pages 报告流程 | 至少一个代表性非破坏场景 |
| C | device-B CUA Driver 浏览器/桌面交互：RDR 执行命令并回传 PNG/JPEG 真实截图（MCP ImageContent，不是 base64 文本） | 真实截图客户端可见；不重做 GUI 自动化 |
| D | 五台设备发现、可达性、设备/账号正确路由，覆盖 host-A、host-B | `list_devices` / `doctor` / 真实调用 |
| E | 慢命令、ACK 丢失、断连、runtime epoch 变化、认证失效 | 证明不重复执行有副作用命令；RDR→RDC fallback 判据可观测 |

真实历史调用分布（用户现场读取的本机累计 usage summary；各设备统计窗口不同，不是统一月度口径）：

| 设备 | 合计 | start_process | read_process_output | read_file | write_file |
|---|---:|---:|---:|---:|---:|
| device-A | 8005 | 6841 | 1018 | 117 | 27 |
| device-B | 428 | 278 | 132 | 12 | 6 |
| device-C | 13 | 12 | 1 | 0 | 0 |
| host-A | 8 | 8 | 0 | 0 | 0 |
| host-B | 51 | 48 | 3 | 0 | 0 |
| **合计** | **8505** | **7187** | **1154** | **129** | **33** |

命令启动 + 输出读取共 8341 次（98.1%），普通文件读写 162 次（1.9%）。因此本次优先保证
命令执行与输出读取的体感、稳定性和恢复语义；不为此新增 Office/PDF/独立 URL 工具、
配置修改或通用 RPC 恢复。

## 2. 接手时的真实状态

已核实（脱敏）：

- 生产 Account Gateway 为独立 systemd unit，`active/running`；MCP 监听 loopback HTTPS，
  Relay 监听公网 TLS；公网入口按 SNI 转发到 Gateway。未认证 `POST /mcp` 返回 `401`，
  `WWW-Authenticate` 的 `resource_metadata` 指向 RFC 9728 文档；文档列出 Auth0 issuer 和
  `rdr:connect`。三台设备（`device-A`、`device-C`、`device-D`）在 Gateway journal 中
  `online`；registry 中 owner 均已绑定。
- Gateway 部署版本为 `1.1.0rc1`，代码支持重复 `--account-client-id`；生产 unit 当前只配置
  一个 client ID。
- Gateway journal 在切换后出现一次 `gateway.token_rejected`，`reason=DecodeError`。
  这是早先无效 token 探针，不是真实 ChatGPT token 证据；不能据此归因 Auth0 或 profile。
  `DecodeError` 发生在 JWT 解码/验签阶段，早于 client ID allowlist 与 scope 检查。
- Auth0 客户端 `$CHATGPT_CLIENT_ID` 可被 `/authorize` 识别（返回 callback URL mismatch，
  而不是 unknown client）；`/oauth/device/code` 对该 client 返回 `unauthorized_client`，
  不能据此判断 app 类型。
- host-A（Debian 12，Python 3.11）已安装旧版 `rdr`，但没有运行 Runtime，也没有 account CLI；
  host-B 是 Gateway 主机，未安装 Runtime。两台都未加入 account registry。
- 本仓库基线：`cd rdr && PYTHONPATH=src python3 -m pytest -q` → 127 passed, 23 skipped
  （MCP 可选依赖未安装，相关测试跳过）。

接手时 ChatGPT 报 DNS 解析失败且插件工具为 0。当时生产 journal 尚无真实 ChatGPT
`initialize`/`tools/list`。后续根因与真实客户端验收见 P0-0。

## 3. 任务与状态

状态：`pending` / `in-progress` / `blocked` / `done`。每一项在 results 文件中有对应证据。

### P0 稳定性：数据通道空闲失效与启动确认（2026-12-12，历史）

> 2026-12-13 修正：Mac 的 48 次 offline / 45 次 `TimeoutError` 已确认为用户关机导致的
> 预期离线，本节不再作为 Mac 稳定性故障的归因。`#208` 的启动确认/恢复语义和本地真实
> 链路复现仍然成立；生产主线转到四台常驻设备。

先修真实连接稳定性；暂停非阻塞的新接口扩展。RDR 优先，RDC 仅在必要 fallback。

真实数据（脱敏）：

- 主设备 `list_devices` 为 online/ready 时，两次真实 `start_process` 返回
  `[offline] RDR connection closed / may have happened`；随后按原 `execution_id` + epoch
  查询均为 `[not_found]`。Gateway 未重启；另一台设备同时正常。
- `get_recent_tool_calls limit=100` 的空闲间隔代理（不是 TCP 抓包）：
  `<30s 34/34` 成功、`30–90s 6/6` 成功、`>=90s 0/4` 成功（4/4 offline）；失败间隔约
  95.7/98.5/180.5/369.9s；失败耗时 147–300ms；随后同 execution_id 查询 not_found。
  累计 181 次 `start_process`、22 次 offline；主设备 18 次 reconnect（含调试，非生产 SLO）。
  空闲间隔只是代理，不能直接断定 NAT 或固定 90s 门限。
- 机制缺口（rc3）：control heartbeat 是独立 `probe()` 新建 client，不代表 Gateway 缓存的
  data client 仍可用；`RelayDevices.client` 的 `connected` 只看 reader task；`_reader_loop`
  把 EOF/reset 汇总为 `connection.closed`；`relay.splice` 任一 pump 完成即关闭双方；缺少
  data channel 活跃度、关闭端和原因证据。

本 PR 的修复（见 [`rdr-start-confirmation-results.md`](rdr-start-confirmation-results.md)）：

- Gateway 缓存的 data client 加空闲 liveness：idle 超过阈值（默认 60s）时，在同一 data
  channel 做轻量 `get_identity` probe；超时或失败则 drop/redial，再发工具请求；不对业务
  命令重放。
- `start_process` 在 `connection_closed`/`timeout` 后做有界 fresh-channel `get_process`
  恢复：找到记录 → 返回已提交结果（`recovered: true`，需另行读取输出）；未找到 → 报告
  查询时刻无 runtime record；later dispatch 仍可能出现，不能判定未执行；不自动重发
  `process.start`；保留 `execution_id`、epoch fencing 和 at-most-once。
- TCP keepalive 的实际参数：Linux `TCP_KEEPIDLE=60`，Darwin `TCP_KEEPALIVE=60`；同时设置
  `SO_KEEPALIVE` 和可用的 `TCP_KEEPINTVL`/`TCP_KEEPCNT`。不假设默认 TCP keepalive 能解决
  90s 级空闲问题；liveness 与 keepalive 同时验证。

新增验收（真实主设备，由 fleet worker 执行；本轮不切生产）：

- 无副作用短命令连续 100 次：无未知执行结果；记录实际失败数与样本量。
- 断连注入前后：相同 `execution_id` + epoch 不重复启动；已提交结果可恢复；未提交有确定
  语义。100/100 只作为本轮样本，不作为 99.9% 统计证明。
- 部署由独立 fleet worker 负责；本交付只提供代码、故障注入和连接机制证据。

### P0 长连接恢复（2026-12-13）

**2026-12-13 用户事实修正。** Mac 的 48 次 offline 和 45 次心跳 `TimeoutError` 来自用户
关机，是预期离线，不是 RDR P0 稳定性故障。没有逐事件映射，不做逐次归因。长期运行设备是
`lemon_32t`、`lemon_hnsw`、`yhn`、`yhn2` 四台。Mac 的验收只要求开机/登录/网络恢复后
自动接入并复用原设备身份，不要求关机期间在线，不修改电源策略，不再投入 Mac 网络根因
专项。

保留的独立结论：#214 的“慢 readiness probe 串行阻塞心跳，导致健康控制连接被判离线”是
本地可复现的协议缺陷，修复和测试保留；#215 的通用 Relay 诊断事件保留，用于四台常驻设备
区分预期维护重启/关机与异常掉线。两者不再被描述为 Mac 断线根因。详见
[`rdr-long-connection-recovery-results.md`](rdr-long-connection-recovery-results.md)。

| ID | 任务 | 状态 | 说明 |
|---|---|---|---|
| L1 | 复现“probe 慢于静默窗口导致 offline” | done | 本地 Gateway+Relay+Runtime，2 s probe 对 1.5 s 窗口，修复前 `online=false, sessions=2` |
| L2 | 心跳与 readiness probe 解耦 | done（代码+测试） | `relay.status` 按 interval 发送最近状态；probe 只读，不重放业务命令 |
| L3 | offline 事件区分冻结与从未上报 | done（代码+测试） | 增加 `session_seconds`、`last_seen_seconds`、`beats`，不含命令/输出/凭据 |
| L4 | 断连后的首次调用 | done（沿用 #208） | 控制重连后旧 data client 不复用，next call 重新 dial；既有回归覆盖 |
| L5 | Mac 侧 sleep/wake 与网络切换证据 | closed | 用户确认为关机导致的预期离线；不再追查 Mac 网络根因，不修改电源策略 |
| L6 | Mac 开机/登录/网络恢复后自动接入 | pending | 只验收自动接入与复用原设备身份，不要求关机在线 |
| L7 | 本地 token 刷新边界：1/8/24 h、并发过期 | done（可控时钟） | `AccountRefreshWindowTest` 2 passed；真实长期 ChatGPT 会话仍未验证 |
| L8 | ChatGPT OAuth 过期/刷新边界 | partial | Gateway 无状态校验并返回 401；ChatGPT 侧刷新与 `offline_access` 不在 RDR 内，未真实验证 |
| L9 | Relay 日志缺口核实 | done（代码级） | Gateway 正常关闭时不写会话结束事件；缺心跳数、最后心跳时间、最大间隔、probe 耗时。结论用于四台常驻设备诊断，不再作为 Mac 根因 |
| L10 | 补低成本诊断事件 | done（代码+测试） | `relay.probe_slow`、`relay.heartbeat_gap`、`relay.session_closed`；不含命令/输出/凭据，不改变心跳与电源策略 |
| L11 | Mac 网络事件关联专项 | closed | 用户已确认关机；不再投入无依据的 Mac 网络根因调查 |
| L12 | #214/#215 制品核对 | done | wheel SHA `c9caafbc…`；已核对 Relay 诊断与 Gateway 字段均在制品内 |
| L13 | 四台常驻设备可回滚发布验收 | done（4/4，即时验收） | 兼容性：Runtime 模块未变，Relay 只改心跳与日志。四台均 `334e96b`，旧 Runtime `10ab85e`/epoch 未变；systemd 与 supervisor 回滚备份保留；RDC 仅作为 Relay 自身恢复通路 |

### 四台常驻设备主线（2026-12-13 起）

长期运行设备：`lemon_32t`、`lemon_hnsw`、`yhn`、`yhn2`。Mac 只保留自动接入与身份复用
验收，不再进入长连接根因或性能主线。

| ID | 任务 | 状态 | 口径 / 证据 |
|---|---|---|---|
| R1 | 核对 #214/#215 制品 | done | wheel SHA `c9caafbc…`；Relay 诊断与 Gateway 字段已在制品内 |
| R2 | 四台设备可回滚发布验收 | done（4/4，即时验收） | Relay-only：只改 Relay 启动路径，保留旧 Runtime/epoch/进程。四台均 `334e96b`，Runtime `10ab85e`，PID/epoch 未变，真实 RDR start/read 退出 0，最终 5/5 Ready；回滚备份已保留。长空闲/长期 SLO 未验证。详见 [`rdr-fleet-relay-upgrade-results.md`](rdr-fleet-relay-upgrade-results.md) |
| R3 | 长连接与异常掉线区分 | partial（短期窗口） | 06:45–11:14 UTC 六条 offline：四次 `IncompleteReadError` 对应 Relay-only 维护窗口（Ready 恢复 0.202/0.290/2.005/2.085 s）；`lemon_32t` 07:38 `TimeoutError` 早于发布；Mac 07:25 排除常驻指标。最后一次升级后无新增 offline；约 2 小时，不构成长期 SLO |
| R4 | 长空闲首次请求 | partial（单样本） | `lemon_hnsw` 距最近 100 条历史中上次调用约 123 分钟（调用间隔代理，不是 TCP idle）；`rdr-r4-idle-hnsw-20261213` epoch 不变、exit 0、eof；connect 1526/start_ack 1088/first_output_total 3105/tool_total 3106 ms。5/30 分钟阶梯与长期结论仍待样本 |
| R5 | 登录 / Token 续期 | partial | 本地 1/8/24 h 与并发过期已用可控时钟覆盖；真实 ChatGPT 侧未验证，不改 Auth0 |
| R6 | 失败恢复 | done（沿用 #208） | 原 `execution_id` + epoch 查询；`not_found` 只表示查询时刻无记录；不跨 provider 盲重放 |
| R7 | HC ls/get/read/send 端到端 | in-progress（opt-in 缓存已修正，待分步发布） | 真实样本：本地 4.48/2.23/2.21 ms；三次 RDR `tool_total` 1092/1088/1157，批量三操作 1197 ms。登录环境缓存改为 **opt-in**：默认 fresh `bash -lc`，保留 profile 函数（`iscc`/`pro_cc`）、alias、动态环境；显式 `RDR_LOGIN_SHELL_CACHE=1` 时短命令 start p50 416.8→6.7 ms、tool_total 411→2 ms。新增 profile function/dynamic env/default-vs-opt-in 回归；11 项 cache 测试通过。Runtime 分步发布由主控协调，默认制品不改变语义；真实 HC 复测待发布 |
| R8 | 调用历史持久化与统计 | done（生产已验收） | Gateway `66c087d` / wheel `53e199fb…` / 26/26 源码匹配；历史路径 `usage.jsonl`，目录 0700/文件 0600/owner `rdr-gateway`；两次 PID 460108→460189，5/5 Ready、epoch 不变，4 条历史保留、`since` 不变、实际 5 条且字段 allowlist。重启期间一次并发 `yhn start_process` 为 `cancelled`、未重放；无 execution ID 关联，不认定与同窗口 exited-0 记录是同一调用。原 #223 制品不得投产。详见 [`rdr-usage-history-results.md`](rdr-usage-history-results.md) |
| R9 | RDC 输出行为兼容 | done（Gateway-only 代码） | `read_process_output` 行 offset/length（含负尾部）与字节 cursor 共存；`interact_with_process` `wait_for_prompt` + `prompt_found`；`get_more_search_results` 结果 offset/length + `next_offset`。PDF/Office/URL、搜索 context/hidden 仍 external。6 项新测试；矩阵 16/22/23 已更新 |
| R10 | 批次制品与发布清单 | done（准备） | 最终 wheel `8c592a03…` 从 `main` `3693c55` 构建；安装后 RDC/usage/login 27 passed；分层、验收和回滚见 [`rdr-batch-20261213-results.md`](rdr-batch-20261213-results.md) |

已提供基线：`lemon_32t` 51 次 `start_process` p50 1202 ms、p95 1778 ms、p99 4351 ms，
48 次读取 p50 361 ms、p95 1830 ms；>5 分钟空闲 6/6 成功，>30 分钟 2/2 成功；#208
启动以来 524/524 start 成功，487 次读取有 1 次 `not_found`，Gateway 1037/1038 请求成功。
这些是不同分母的小样本，不作为端到端 SLO。

### RDC 行为对照与稳定性优先级（2026-12-12）

真实基线（脱敏）：

- RDC 设备端 `get_usage_stats`：主设备 74 天、8119 次 local tool calls、8114 successful /
  5 failed（99.938%）。这是 RDC 设备端统计，不含所有云端失败，分母不能与 RDR Gateway
  直接等同。
- RDR #208：当前 40 次 `start_process` + 39 次 `read_process_output`，0 failure；五台设备
  实际 start/read `exit_code=0`（小样本，不是 SLO）。
- 同设备、同命令 A/B（主控执行）：`printf PARITY_BEGIN; sleep 4; printf PARITY_END`。
  RDR：`start_confirmed`、cursor 恢复、`exit_code=0`；RDC：PID、`read_process_output`、
  `exit_code=0`。两条路径均成功；不据此宣称 RDR 在所有行为上等于 RDC。
- RDC 公开契约：3s 内返回 PID 或 call_id；支持 `get_tool_result`、输出读取、提示符检测与
  历史。官方 Launcher beta FAQ 说明登录后自动启动/复用设备身份；自动更新可能中断工作；
  延迟网络启动可能需要手动 Restart；不保证 pre-login 或无中断更新。offline FAQ 说明
  暂时网络中断数分钟内自动重连；Mac runtime 保持唤醒。参考：
  <https://desktopcommander.app/help/devices/launcher-faq>、
  <https://desktopcommander.app/help/troubleshooting/remote-cant-find-computer>。

优先级（行为优先，不追工具数量）：

1. **transient 断连 / 失效缓存 / 超时 / same id+epoch 恢复。** #208 已实现 cached data
   client 的 idle liveness/redial、start fresh-channel recovery、send/close deadline；
   隔离 canary 故障注入通过，主设备 A/B start/read 通过。没有可复现的启动/读取缺陷时，
   不再加 retry、命令或 Runtime 重写；主设备 100 次无副作用短命令与断连注入列为验收。
2. **真实 HC 并发、长任务可完成性、跨会话继续读取、异常可诊断性。** 五台设备 start/read
   exit0；两台设备 device-local 100/100。真实 HC 并发/长任务/跨会话仍需验收；当前证据
   不足以判定缺陷，列为验收与可观测性，不先改 Runtime。
3. **tool-level 统计分母 / 错误分类 / 三段链路关联。** RDC 的 99.938% 是设备端分母，
   不能与 RDR Gateway 直接比较；RDR 当前 40/39/0 是小样本。Gateway request ↔ Relay
   channel ↔ Runtime registration 的关闭端/原因和 tool result 关联仍缺；列为可观测性
   验收，不在无复现缺陷时新增协议、命令或扩大压测。

非目标（RDC 也未承诺，不纳入当前 P0 架构目标）：Runtime 重启后的自动恢复、无中断自动
更新、HA、多 gateway。RDR 仍为默认；RDC 仅在必要 fallback，复用历史数据和少量成对样本。
版本、启动与休眠恢复的最新验收见下一节。

### Fleet 稳定性收敛（2026-12-12）

用户在真实 ChatGPT 完成五台设备的 `doctor`、`start_process`、`read_process_output` 和
`get_process`。五台均返回完整双标记、`cursor=26`、EOF 和退出码 `0`。本轮沿用该验收。
用户另通过现有 RDR 只读核对四台 Linux 的实际运行 Relay、执行 Runtime 和进程祖先链。
八个进程的解释器及 source digest 均匹配 #208。详细证据见
[`rdr-fleet-fingerprint-results.md`](rdr-fleet-fingerprint-results.md)。

| ID | 任务 | 状态 | 说明 |
|---|---|---|---|
| F1 | 四台 Linux 的 Relay、Runtime source digest | done（4/4） | 用户通过现有 RDR 读取运行进程。Chief 从 #208 和 main 重算同一摘要。D2 另有此前的独立 SSH 读回 |
| F2 | 按指纹判断设备版本漂移 | done | D1–D4 的 Relay、Runtime 均匹配 `10ab85e`，这批 Linux 无版本漂移 |
| F3 | Linux Relay 退出 3 后的 supervisor 策略 | done（4/4 配置核验） | `yhn`/`yhn2` systemd 已生效 `Restart=always` 与 `RestartPreventExitStatus=3`；`lemon_32t`/`lemon_hnsw` 容器 `[program:rdr-relay]` 为 `autostart=true`、`autorestart=unexpected`、`exitcodes=0,3`、`startsecs=2`、`startretries=5`、`stopasgroup/killasgroup=true`，两台 RUNNING。这是配置核验，不等于已在生产注入退出 3 |
| F4 | Mac 开机/登录/网络恢复后自动接入 | pending | 只验收自动接入与复用原设备身份，不要求关机在线，不改电源策略 |
| F5 | 四台常驻设备的生产 idle/disconnect 与 `tools/list=48` | pending | 主线转向 `lemon_32t`、`lemon_hnsw`、`yhn`、`yhn2`；区分计划维护与异常掉线，真实客户端结果仍需观测 |

本轮交付只读证据与文档候选。Chief 按项目门禁处理合入。生产 unit、设备升级、Gateway 切换及发布另行授权。

### 图标与真实调用标识（2026-12-13，用户明确 deferred）

2026-12-13 用户明确：图标为非阻塞客户端问题，标为 deferred，不再投入。以下保留代码与
wire metadata 结果，供以后需要时查阅；不再安排 UI 验证或部署。

主控已在插件编辑器发布过 1.1.0 的 `logo` / `composerIcon`，但实际调用区域仍显示通用
connector 标识。插件品牌配置、插件 manifest、MCP `serverInfo` / `tools/list` icons 是
不同层，不能用协议元数据推断 UI 已渲染。详见
[`rdr-icon-results.md`](rdr-icon-results.md)。

| ID | 任务 | 状态 | 说明 |
|---|---|---|---|
| I1 | 128×128 SVG 资源入库 | done | 无外部引用；wheel 打包 `rdr/icon.svg` |
| I2 | `serverInfo.icons` 声明 | done（代码+wire test） | Gateway 用公网源的 `/rdr-icon.svg`；stdio 用 data URI |
| I3 | 现有工具 `tools/list` icons | done（代码+wire test） | 所有工具共享同一 Icon，不新增图标工具，不改 schema/auth |
| I4 | 同源只读图标路由 | done（代码+测试） | `GET /rdr-icon.svg` 返回 `image/svg+xml`，不要求 bearer token |
| I5 | 依赖兼容 | done | mcp 1.26.0 与 1.30.0 均支持 `icons`；按签名探测，不支持时不声明 |
| I6 | Gateway 部署与公网只读核对 | deferred | 用户明确非阻塞，不再投入 |
| I7 | ChatGPT 执行区域真实渲染 | deferred | 用户明确非阻塞，不再投入 |

### P0-0 ChatGPT 工具注册为 0（先于 33/33）

2026-12-11 用户确认：ChatGPT RDR 插件详情显示 0 个已发现接口，不是模型不选择工具。
公网 401 / PRM 正常，生产代码有 34 个工具（本 P0-0 commit 保持 34，不新增工具），所以下一步先证明并修复
“ChatGPT 发现不到工具”，不继续补工具。

真实请求在 MCP SDK 的 HTTP transport security 层返回 HTTP 421。反向代理传入的合法公网
Host 未进入 SDK 的默认 allowlist。rc3 从明确配置的 public URL 派生精确 Host 和 Origin，
并保留原有授权检查。脱密复盘随 [PR #204](https://github.com/feng-y/skill/pull/204) 交付。

| ID | 任务 | 状态 | 证据 / 说明 |
|---|---|---|---|
| T0.1 | 用受授权 token + 官方 MCP Inspector/SDK 对生产执行 `initialize` + `tools/list` + `list_devices` | done via real ChatGPT E2E：`initialize` 200、`tools/list` 200 count=34、`list_devices` 3/3 | 真实 Auth0 token 已通过 SDK；`oauth_probe.py` 保留为复核工具 |
| T0.2 | 每个工具声明 `_meta.securitySchemes=[{"type":"oauth2","scopes":["rdr:connect"]}]` 与准确的 `readOnlyHint` / `destructiveHint` / `openWorldHint` | done（代码+测试） | 仅 account mode；stdio adapter 不声明 OAuth；不宣称为根因修复 |
| T0.3 | 请求级诊断：认证前有界读取 method；`gateway.http` 记录 request_id/status/rpc/rpc_state/tools_count/UA/elapsed；`list_tools` handler 记录实际工具数；不记录 header/body/参数/结果 | done（代码+测试） | 401 提前拒绝也记录 method；空数组 vs 非空但未导入可区分 |
| T0.4 | 区分纯 OAuth 与混合 OAuth：当前保持纯 OAuth（服务端 JWT）；不为了发现工具开放 `initialize`/`tools/list` 或移除 JWT/owner | done（决策） | 混合模式未实现；纯 OAuth 仍阻塞再评估 |
| T0.5 | 刷新流程：部署/重启 → ChatGPT Plugins → Refresh → 新会话 → 确认工具非零 | done：rc3 后 Refresh tools 实际导入 34 tools（Read 19 / Write 15） | 新 Try in chat 会话完成真实调用 |
| T0.6 | ChatGPT 插件详情确认非零工具并成功调用 | done：34 tools；RDR-only `list_devices` 3/3、`doctor`、`start_process`、`read_process_output` 均成功，Gateway 4 个 `tools/call` 200 | P0 接入通过 |
| T0.7 | 若仍 0：用 `gateway.token_rejected` 固定 reason/布尔值区分 opaque / audience / issuer / subject/profile/client；不记录库异常原文或 header/claim 值，诊断不影响认证 | done（代码+测试） | 非字符串 claim fail closed，不产生 500 |
| T0.8 | 真实 OAuth 探测：`oauth_probe.py` + 现有 ChatGPT client，真实 Auth0 token 调生产 `initialize`/`tools/list`/`list_devices`；可选 refresh | 保留为独立复核工具 | ChatGPT 真实 token 已通过 SDK；probe 仍可用于离线/CI 复核 |
| T0.9 | offline_access / 重新授权路径：Auth0 discovery 已列 `offline_access`；旧授权无此 scope；官方要求 metadata 变化后 recreate app | pending（非当前阻塞） | 不把 offline_access 当已证根因 |
| T0.10 | mixed 对照端点：仅当真实证据表明纯 OAuth 已通但 ChatGPT 不发 discovery，或 connector 明确是 mixed | not needed（证据不支持） | 纯 OAuth 已通；不实现 |
| T0.11 | ChatGPT 报 DNS 失败：定位实际 hostname；比对完整 RFC 9728/8414 discovery 路径 | resolved by 421 root cause；不扩展 DNS 变更 | host-B/Auth0 均可解析；未改 DNS/TLS |
| T0.12 | 插件身份查询复核：名称 `RDR` 与已安装 `plugin_asdk_app_…` 返回同一 Primary link_id/scopes；同后缀 `dev-…` 返回 `not_installed` | pending（非当前阻塞） | 不判定绑定错乱 |
| T0.13 | 公网 Host/Origin transport security：从 `--public-url` 严格派生 allowlist；保留 loopback、DNS rebinding、Origin、JWT/owner/scope | done + deployed + real E2E（rc3） | 合法 Host 200 / 34 tools；bad Host 421；bad Origin 403；无 token 401；缺 scope 401/403 |
| T0.14 | `server/discover`：rc3 后返回 400，客户端正常 fallback | observed；不扩展 | 不实现自定义 handler |

当前 P0 状态：**接入通过**。rc3 后 ChatGPT Refresh tools 导入 34 tools（Read 19 / Write 15）；
新 Try in chat 会话只用 RDR 完成 `list_devices`（3/3）、`doctor`、`start_process`、
`read_process_output`，得到 marker、真实 hostname、`state=exited`、`exit_code=0`、`eof=true`；
Gateway 对 4 个 `tools/call` 均 200。`server/discover` 400 由客户端正常 fallback，不扩展。
剩余：33/33 RDC 契约矩阵、host-A/host-B 两台设备、图片/文件/UI、真实 hc agent 与跨会话
恢复、RDR First / RDC fallback。

P0 真实验收通过后，既有 Worker 在 [PR #205](https://github.com/feng-y/skill/pull/205) 继续
图片、文件、hc 控制、账号身份与调用恢复。注册工具名只证明发现契约，逐项行为以矩阵为准。

2026-12-11 部署回执：controller 已安装/切换 rc2；生产 3/3 Relay `online/ready`、public PRM 200、
未认证 `initialize` 401 且 `gateway.http` 记录 `rpc=["initialize"]`、registry 不变。尚无真实
ChatGPT `initialize`/`tools/list`；真实 E2E 仍未验收，根因未定。等待用户触发一次 Refresh。

官方契约核对（2026-12-11）：

- `https://developers.openai.com/plugins/deploy/connect-chatgpt`：修改工具、schema、annotations
  或 auth 后，部署/重启 server → ChatGPT Plugins 打开连接 → **Refresh** → 确认 metadata
  已变化 → 新会话重测。
- `https://developers.openai.com/plugins/build/auth`：ChatGPT 使用 OAuth 2.1 authorization
  code + PKCE（S256）；resource server 必须回显 `resource` 并校验 `aud`/scope。按工具的
  `_meta.securitySchemes` 用 `noauth` / `oauth2`（带 scopes），并提供运行时
  `_meta["mcp/www_authenticate"]` challenge。纯 OAuth 模式下 `initialize`/`tools/list` 仍需
  认证；混合 OAuth（“OAuth or no authentication”）才把这两个请求放开，并按工具声明决定
  认证。本计划保持纯 OAuth，不为发现工具开放执行/文件/设备数据。
- `https://developers.openai.com/plugins/reference`：`securitySchemes` 是 `_meta` 兼容镜像；
  `readOnlyHint` / `destructiveHint` / `openWorldHint` 是工具注解；`mcp/www_authenticate`
  放在 error tool result 的 `_meta`。

### P0-1 ChatGPT 工具发现 / 授权 / 调用

| ID | 任务 | 状态 | 依赖 / 说明 |
|---|---|---|---|
| T1.1 | 增加 token 拒绝诊断 | done | T0.7；仅记录固定原因和布尔值 |
| T1.2 | 核对现有 OAuth 配置能否完成 P0 | done | rc3 以现有授权完成真实工具发现和调用 |
| T1.3 | 真实 ChatGPT `list_devices`、`doctor`、异步 `start_process` 与 `read_process_output` | done | 初次验收 3/3。最新用户验收扩展到五台，含 `get_process`，见 Fleet 稳定性收敛 |
| T1.4 | 真实 RDR 文件读写 | done（真实设备） | `lemon_32t` 经真实 RDR `write_file`/`read_file`/`get_file_info`：UTF-8 三行 57 bytes，完整读回一致；`offset=1 length=2` 返回第二三行，`offset=-1 length=1` 返回第三行；`lines_complete=true`、`lines=3`、mode 0600；临时文件已 unlink 并验证不存在，exit 0。这是 RDR 工具证据，不是 ChatGPT UI 验收 |

### P0-2 MCP 原生图片返回

| ID | 任务 | 状态 | 依赖 / 说明 |
|---|---|---|---|
| T2.1 | 新增 `read_image` MCP 工具，复用受授权文件传输，返回 `ImageContent` | done（本地） | `test_read_image_returns_image_content_and_keeps_text_reads`、`test_read_image_through_relay` |
| T2.2 | 通过 MCP 读取图片，核对 MIME、base64 和超限失败 | done（本地） | MCP fixture 验证 PNG、JPEG 的 MIME 和原始字节。Relay fixture 验证 PNG。`tests/test_resume_integrity.py` 覆盖声明尺寸超限及传输中增长。真实截图显示见 T2.3 |
| T2.3 | 真实 CUA 截图读取；客户端显示验收 | blocked | 需要 device-B CUA Driver / ChatGPT 侧配合 |

### P0-3 host-A、host-B 接入

| ID | 任务 | 状态 | 依赖 / 说明 |
|---|---|---|---|
| T3.1 | 核对 host-A/host-B 的真实设备、Runtime 版本、relay 部署规范 | in-progress | 两台均有 #208 部署期证据。当前运行指纹见 F1 |
| T3.2 | 核对两台设备的 Runtime、Relay、命令与文件回测 | done | 沿用 #208 两台设备本地 100/100、文件和断连恢复证据 |
| T3.3 | host-B 拓扑决策：Gateway 主机不得形成恢复路径上的循环依赖 | pending | 恢复路径的拓扑验证另行处理 |
| T3.4 | 生产 enroll + owner 绑定 + online/ready 验收 | done | #208 部署后五台 online/ready。用户的五设备 ChatGPT 工具结果见 Fleet 稳定性收敛 |

### P1-4 RDR First / RDC Fallback

| ID | 任务 | 状态 | 依赖 / 说明 |
|---|---|---|---|
| T4.1 | 写清可路由执行入口、能力边界、fallback 判据 | done（判据） | 见「目标与边界」；恢复查询用 `execution_id`、epoch 和 cursor |
| T4.2 | 对照 RDC 真实 workflow，确认 RDR 已覆盖 / 缺口 | in-progress | 独立 hc core 上通过 RDR MCP/Runtime 完成普通进程 fixture 的 `hc run/ls/get/label/send/wait/read`；Relay 重连 fixture 通过；真实 ChatGPT hc 调度待验收 |
| T4.3 | 验证执行不确定时按原 `execution_id` 与 epoch 查询 | in-progress：连接失败后自动 fresh-channel 恢复已实现并有本地故障注入 | 已提交记录返回 `recovered`；no record 只表示查询时刻无记录，不判定未执行；真实 ChatGPT 到 RDC 的 fallback 演练待 fleet 验收 |

### P1-5 通用工具调用恢复

| ID | 任务 | 状态 | 依赖 / 说明 |
|---|---|---|---|
| T5.1 | 隔离复现 `start_process` 请求写入前、写入后、Runtime 登记后，以及确认启动后读取首段输出时的断连 | done（本地窗口）：`tests/test_start_registration.py` 5 passed | 登记前断连 → 当前查询 `not_found`；完整请求但回复丢失 → 记录可查；同 id+epoch 重试只在记录仍保留时 marker 只写一次 |
| T5.2 | 确认 start / read / cursor / epoch 的已有覆盖，补齐使用原 `execution_id` 和 epoch 的回归 | done（本地） | `get_tool_result` 接受原 epoch 并拒绝旧 epoch。`start_process` 明确记录裁剪、epoch 变化和 `not_found` 的恢复边界 |
| T5.3 | 定位两次真实中断发生层级 | in-progress：已用真实空闲间隔代理定位到启动确认前的 data channel；机制与证据见 P0 稳定性小节 | 需要同一调用的 Gateway/Relay data channel 活跃度、关闭端和 Runtime 登记 trace；#207 的 keepalive 实际参数与本 PR 的 liveness/recovery 已加入本地验证 |

现场证据：同一 ChatGPT 会话在两台设备上分别遇到一次 `start_process` 返回
`[offline]` 与 `connection closed`，并提示启动结果不确定。按原 `execution_id` 与 epoch
查询均为 `not_found`。设备随后恢复可用，复盘记录 epoch 不变。部署的 rc3 仅在 MCP handler
调用设备端 `process.start`、收到启动确认前捕获 `connection_closed` 时添加 `may have happened`。
因此，错误来自 Gateway 内部等待设备响应的通道。现有证据无法定位最先断开的链路，也无法区分
未登记、登记延迟或记录裁剪。本地复现覆盖登记前断连后查询为 `not_found`，以及完整请求的
回复丢失后记录仍可查。

恢复与 fallback 判据：

- `get_process`/`get_terminal` 返回记录 → 继续使用该记录；不重放、不 fallback。
- 当前查询未找到记录 → 注册延迟或记录裁剪也可能；不能因此自动以同 id 重试。只读/无副作用
  操作可重试；有副作用操作需先确证未提交/未执行（设备可观察状态），否则不重放。
- 记录被裁剪后，同 id 可以重新执行；同 id+epoch 的幂等性只在记录仍保留时成立。
- `epoch_mismatch` 或 epoch 改变 → 旧 runtime 可能已执行；不重放、不跨 provider 重放；
  只有确证未执行才可重新发起。
- 任何 `[offline] connection closed` 且未拿到启动确认 → 保留执行不确定性；按原
  `execution_id`/epoch 查询后才决定。跨 provider fallback 仅在有确证未提交/未执行时安全。

两条网络路径的首轮 ICMP 和 TCP 探测表现不同。第二轮无有效样本。网络观测暂不能解释
两次调用中断，Gateway 选择留待有足够证据和明确授权后处理。

### P1-6 账号身份 / 连接诊断

| ID | 任务 | 状态 | 依赖 / 说明 |
|---|---|---|---|
| T6.1 | 最小 MCP 工具返回已验证的账号身份和授权范围 | in-progress | 隔离 Gateway fixture 按两个账号验证 `who_am_i` 与设备 owner 隔离，响应不包含 token。真实 ChatGPT 返回待验收 |
| T6.2 | 记录 401（未带 token / token 不可解码）、403（scope/owner）、offline/ready 的观测矩阵 | pending | 不输出 token/secret |

### P0-0b 33/33 RDC 工具契约兼容

契约基线为现场导出的 33 项 RDC connector descriptors。逐项矩阵见 [`rdc-33-tool-matrix.md`](rdc-33-tool-matrix.md)，列为
name / schema / behavior / evidence / remaining gap。

| 组 | 任务 | 状态 |
|---|---|---|
| 缺失 12 项 | `get_tool_result`、`kill_process`、`list_remote_tool_calls`、`list_sessions`、`read_remote_support_article`、`report_remote_support_outcome`、`review_device_call`、`search_remote_support`、`set_config_value`、`shutdown`、`who_am_i`、`write_pdf` | 8 项实现或映射，仍须逐项验收。4 项返回 `[unsupported]`，按矩阵记录剩余行为 |
| 同名 21 项 | 逐项核对参数名、默认值、设备选择、返回结构、分页、错误与执行生命周期；兼容 `deviceId` 与 `device` | done（核心参数/设备别名）；格式与部分 RDC 分页参数见矩阵 partial |
| 进程语义 | RDC `list_processes` 是系统进程；RDR 同名工具是受管执行进程。用参数/模式区分，不能破坏现有 RDR 客户端 | done：`deviceId` 默认 system；`device` 保持 managed；`scope` 显式选择 |
| 安全映射 | `pid` ↔ `execution_id`/`epoch`；`kill_process` 必须先观察 PID + `started_at` + epoch，再信号；不盲目按 PID 重放 | done：managed 记录按 execution_id/epoch；system 记录按 started_at + epoch |
| 文件格式 | `read_file`/`read_multiple_files` 支持 text/image/PDF/Office/URL；`write_file`/`edit_block` 对应格式；`write_pdf` 创建/编辑；复用现有文件传输，不用 shell workaround | partial：text + `read_image`；URL/PDF/Office/Excel 与 `write_pdf` fail-closed |
| 宿主审批 | `review_device_call` 必须依赖正式宿主审批能力；缺失时 fail closed 并标记未覆盖，不伪造审批 | done：`[unsupported]`，不伪造审批 |
| 支持闭环 | `search_remote_support` / `read_remote_support_article` / `report_remote_support_outcome` 提供 RDR 自己的文档、身份、用量与故障闭环，不假装 RDC 厂商服务 | done：RDR-native 文章 + 本地 outcome 记录 |
| 危险操作 | `shutdown` / `set_config_value` / `kill_process` 只在隔离测试设备验证；保留现网和 RDC | `kill_process` 本地 managed 测试通过；config/shutdown fail-closed；生产未执行 |

### P1-其他缺口 disposition

| 缺口 | disposition | 理由 |
|---|---|---|
| 原生二进制上传/下载 | 复用现有 `rdr get/put` 与 `client.download/upload`，不新增 MCP 协议 | 文件传输已覆盖；图片走 `read_image` |
| 配置修改 | 在 33/33 内实现 RDC 兼容的 `get_config` / `set_config_value`；只暴露 RDR 真实支持的键，变化只在隔离设备验证 | 不再以“无 workflow”排除 |
| 审批体验 | `review_device_call` 依赖正式宿主审批；没有该能力时 fail closed 并标记未覆盖 | 不伪造用户审批，不绕过平台阻断 |
| Office / PDF / URL | 在 33/33 内实现；复用受授权文件传输，网关侧可选 `[documents]` 依赖；不允许 shell workaround 冒充原生接口 | 用户已把格式处理列为必需 |
| 通用 RPC / 进程恢复 | 不新建异步存储；RDC `get_tool_result` / `list_remote_tool_calls` 映射到现有 `execution_id` / `epoch` / `get_process` | 避免重复实现进程恢复 |
| RDC 厂商支持服务 | 提供 RDR 自己的文档、身份、用量与故障闭环，返回 `provider: rdr` | 不假装 RDC 厂商服务 |

## 4. 需要用户 / 审批的步骤

1. Auth0 侧确认：API 的 JWT Profile 是否为 RFC 9068；API identifier 是否与
   `--public-url` 完全一致；Resource Parameter Compatibility Profile 是否开启；ChatGPT
   Regular Web App 的 client ID 是否已加入 Gateway allowlist。
2. 批准把包含 P0-0 诊断 / 工具 metadata 的新 wheel 部署到生产 Gateway（或先部署到隔离端口）。
3. 批准 host-A / host-B 的生产 enroll 与 owner 绑定；确认 host-B 是否允许 relay 自依赖。
4. 任何生产入口切换、合入或发布都需明确批准。本计划不自行修改现网、不自行切换入口。

## 5. 验收顺序

1. 本地：单元 / 集成测试、stdio MCP 客户端；图片/33 项按后续 PR 验收。
2. 生产只读：未认证 discovery、journal、registry、设备 online/ready。
3. 真实客户端：ChatGPT connector（用户操作）→ `list_devices` → `doctor` → 文件读写 →
   真实命令；记录调用次数、耗时、失败类别。
4. 真实设备 workflow A/B/C/D/E；不能完成的项记录为 unverified，不用模拟结果替代。
5. 输出 PR：实现 diff、测试、证据、缺口、下一步；不合入、不发布。
