# RDR 2026-12-13 批次收口与发布清单

本文件汇总本批次的代码、测试、真实证据、制品和分步发布边界。生产切换由主控通过现有
RDR/RDC 独立通路执行；本文件不替代主控的维护窗口和回滚决定。

## 1. 当前生产状态（主控核实）

- 5/5 Ready：`lemon_32t`、`lemon_hnsw`、`yhn`、`yhn2` 和 Mac。
- Gateway `66c087d`，R8 调用历史已生产验收；四台常驻 Relay 为 `334e96b`，Runtime 仍为
  `10ab85e`。
- 调用历史 108 条，其中 1 次维护窗口取消；这不是端到端 SLO。
- 四台 Relay-only 发布和 Runtime epoch 保持已完成；Mac 未重启。

## 2. 最终制品

- wheel：`rdr_runtime-1.1.0rc3-py3-none-any.whl`
- SHA256：`a46b90834b9b1ccf27169acd4afe74a560d563544f2b54235d698ff88bd9bf56`
- 源码：`origin/main` `c5658f9`（包含 #214/#215/#218/#225/#227/#229/#230/#233/#238，
  以及已合入的 #232 rdr 变更）。
- #233 修复了行模式 `eof`/`start`/metadata、搜索 result 分页的提前 `finished`/整页
  cursor、prompt 等待的 metadata/读取上限；#238 增加本地图片和 URL 读取。
- 安装后验证：RDC 11、usage history 6、login cache 11、`test_mcp` 10、contract lint 7，
  共 45 passed、1 skipped。测试 venv 复用已装好的 `[mcp,system]` 依赖，wheel 用
  `--no-deps --force-reinstall` 安装；内部 pip index 当时对 pytest/psutil 暂不可用。
- 各 PR 的四平台 CI 均通过；本 wheel 从合入后的 `main` 构建。

## 3. 变更分层

| 层 | 内容 | 是否需要重启 |
|---|---|---|
| Gateway-only | RDC `read_process_output` 行分页/tail、`interact_with_process` prompt wait、搜索 result 分页（#230）；`read_file` 本地图片与 URL 读取（#238，MCP 代码在 Gateway/stdio adapter，HTTP GET 由设备 helper 发起）；图标 wire metadata（#218，UI deferred）；usage history（#225/#229，已部署） | 新 Gateway wheel 才需要重启 Gateway；设备 Runtime/Relay 不需要为 URL 升级 |
| Runtime-only | 登录环境缓存改为 opt-in（#229）；默认仍是 fresh `bash -lc`，默认行为与 `10ab85e` 相同 | 只有需要 opt-in 缓存时才需要重启 Runtime |
| Relay | 无变化；保持 `334e96b` | 否 |

## 4. Gateway 发布与回滚

1. 新 venv 安装最终 wheel，确认 `rdr-gateway --help` 和 `import rdr`。
2. 备份 unit；保留现有 `--usage-history /var/lib/rdr-account-gateway/usage-history/usage.jsonl`
   以及目录/文件权限（0700/0600，owner `rdr-gateway`）。
3. 只把 unit 的 venv 路径改为新 venv；`daemon-reload` 后只重启 Gateway。
4. 验收：
   - 5/5 Ready，未授权 MCP 401；
   - `get_usage_stats`/`get_recent_tool_calls` 仍包含部署前记录，`since` 与保留窗口一致；
   - `read_process_output` 的 `offset`/`length`（含负 offset）和 `next` 字节 cursor 正常；
   - `interact_with_process` `wait_for_prompt` 返回 `prompt_found`；
   - `get_more_search_results` `offset`/`length` 返回 `next_offset`；
   - 图标 wire metadata 存在，但 ChatGPT UI 不验收（deferred）。
5. 回滚：恢复 unit 备份并重启旧 venv。旧代码会拒绝新的 RDC offset/length 参数；调用方
   回到 cursor 模式即可。历史文件可保留或删除。

## 5. Runtime 发布（可选）与回滚

- 默认部署不改变 shell 语义。只有需要 `RDR_LOGIN_SHELL_CACHE=1` 的性能收益时，才在
  维护窗口按台重启 Runtime。
- 步骤：新 venv 安装最终 wheel；备份 Runtime unit；只改 Runtime unit 的 venv；重启
  Runtime。Relay/Gateway 不动。Runtime 重启会改变 epoch 并终止活动进程/terminal。
- 验收：`type -t iscc`、`type -t pro_cc` 为 `function`（不输出函数体）；HC 只读操作正常；
  如需缓存，先设置 `RDR_LOGIN_SHELL_CACHE=1` 并确认命令不依赖非导出变量/alias/函数。
- 回滚：Runtime unit 恢复到 `venv-main-10ab85e`，只重启 Runtime；epoch 会再次改变。

## 6. 实际支持 / 未支持矩阵

已支持并有证据：

- 文本 `read_file`：行 offset/length（含负 offset 尾部）、`lines`/`lines_complete`、
  mode、`next_cursor`；`lemon_32t` 真实 57 bytes、三行、offset/length、0600、清理通过。
- 本地图片 `read_file`：PNG/JPEG/GIF/WebP 直接返回 MCP ImageContent + 元数据；
  `read_image` 仍保留；超过 8 MiB 的二进制保留 metadata/明确错误。
- URL `read_file(isUrl=true)`：所选设备原生 HTTP(S) GET，支持 text/HTML/JSON 与图片；
  8 MiB 上限、重定向/超时/正常 TLS 校验；URL/凭据不回显；快照语义，cursor/revision
  拒绝，offset/length 作用于本次响应。可控 fixture 覆盖 text/HTML/JSON、PNG、重定向、
  超限、404、非法 scheme 和 binary。
- `read_process_output`：行分页/tail 与字节 cursor 共存；cursor 与 offset 互斥。
- `interact_with_process`：`wait_for_prompt` 有界等待，返回 `prompt_found`；提示符是
  启发式，不是 PTY 级 shell 解析。
- `get_more_search_results`：结果对象 offset/length 分页，返回 `next_offset`、
  `total_results`、`finished`；字节 cursor 模式保留。
- 调用历史：最近 1000 条、保留窗口统计、跨 Gateway 重启保留、0600、allowlist 字段。
- Relay 诊断：`session_closed`、`heartbeat_gap`、`probe_slow`；四台已部署。
- 启动恢复：原 execution_id/epoch、`not_found` 语义、不盲目重放。

明确未支持 / external：

- PDF/Office/Excel 读取和 `write_pdf`：没有可选 documents 依赖，不做 shell
  workaround；标为 external。URL 已支持，不再属于 external。
- 搜索 `contextLines`、`earlyTermination`、`includeHidden`：Runtime 搜索 helper 不支持，
  失败关闭，不新增依赖。
- `review_device_call` 宿主审批：不伪造；`shutdown`/`set_config_value` fail-closed。
- ChatGPT 图标执行区域：协议元数据已合入，但 UI 未验收，用户明确 deferred。
- OAuth 真实长期续期、offline_access、长期 SLO：当前窗口无法证明，标为 external/需观察。
- Mac 自动接入：只保留已有事实/观察，不要求关机在线。

## 7. 真实证据摘要

- Relay-only 4/4：`yhn2`/`yhn`/`lemon_hnsw`/`lemon_32t`，Runtime PID/epoch 未变；真实
  RDR start/read 退出 0；systemd 与 supervisor 回滚备份保留。
- 发布窗口 6 条 offline：4 条与维护窗口对应，Ready 恢复 0.202–2.085 s；`lemon_32t`
  07:38 TimeoutError 早于发布；Mac 07:25 排除常驻指标。
- R4：`lemon_hnsw` 约 123 分钟调用间隔代理，epoch 不变、exit 0/eof，connect 1526/
  start_ack 1088/first_output_total 3105/tool_total 3106 ms。
- R7：本地 ls/get/read 4.48/2.23/2.21 ms；三次 RDR tool_total 1092/1088/1157；
  批量三操作 1197 ms；opt-in 登录缓存 416.8→6.7 ms（默认不启用）。
- R8 生产：Gateway `66c087d`、PID 460108→460189、5/5 Ready、epoch 不变、历史 4→5 条、
  `since` 不变；一次并发 start 取消且未重放，不声称零影响。
- 文件 T1.4 与 supervisor 4/4 配置核验见
  [`rdr-first-results.md`](rdr-first-results.md) 和
  [`rdr-fleet-relay-upgrade-results.md`](rdr-fleet-relay-upgrade-results.md)。

## 8. 轮换与回滚点

- Gateway unit 备份：`/var/backups/rdr-auth0/rdr-account-gateway.before-main-66c087d.service`
  （本次新部署另存新备份）；旧 venv 保留；usage history 文件保留。
- Runtime 旧 venv：`/opt/rdr-fleet/venv-main-10ab85e`；Runtime unit 备份。
- Relay：systemd 备份 `/var/backups/rdr-fleet/before-relay-main-334e96b/rdr-fleet-relay.service`；
  supervisor 备份 `/var/backups/rdr-relay/before-relay-main-334e96b/supervisord.conf`。
- 回滚只动对应组件；不同时重启 Gateway、Relay、Runtime。
