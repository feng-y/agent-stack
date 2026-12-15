# RDC 33 项 MCP 工具契约矩阵

契约基线来自现场导出的 RDC connector descriptors（33 项，含 name、description、TypeScript
signature）。RDR 实现以 PR #205 为准。真实 ChatGPT 证据来自已部署的 rc3。

状态：`covered-real`（真实 ChatGPT 证据）、`covered-local`（本地回归）、`partial-local`（部分行为/参数明确拒绝）、`fail-closed`（明确拒绝，不伪造）、`unverified`（未验收）。首表保留契约基线分析；当前唯一状态以 `状态` 列为准。

| # | RDC 工具 | 状态 | RDC 参数（signature） | RDR 现状 / 映射 | 行为兼容 | 证据 | 剩余缺口 |
|---:|---|---|---|---|---|---|---|
| 1 | list_devices | covered-real | `{}` | `list_devices`（同名） | done：返回设备、online/ready、epoch、identity | `tests/test_mcp.py`、`tests/test_gateway.py` | 返回结构字段名与 RDC 的 `deviceId` 对齐需逐项确认 |
| 2 | who_am_i | covered-local | `{}` | `who_am_i` → `get_account` + usage | 返回 `provider: rdr`、已验证的 issuer/subject/scopes/client_id 和 RDR 用量 | `tests/test_account.py`、`tests/test_rdc_compat.py` | RDC 套餐和厂商用量百分比不适用于 RDR。真实 ChatGPT 身份显示待验收 |
| 3 | get_tool_result | covered-local | `{call_id}` | `get_tool_result` → `get_process` | `call_id` 对应 `execution_id`。恢复时传原 epoch，旧 epoch 返回 `[stale]` | `tests/test_rdc_compat.py::test_get_tool_result_checks_original_epoch` | RDR 结果来自受管进程记录。真实客户端待验收 |
| 4 | list_remote_tool_calls | covered-local | `{limit?=20, 1..50}` | `list_remote_tool_calls` -> managed records | covered-local：基于受管执行记录；无 RDC 后台调用列表 | `tests/test_rdc_compat.py` | 真实客户端未验收 |
| 5 | shutdown | fail-closed | `{deviceId?}` | 无 | fail-closed：`[unsupported]`，RDR 无 relay shutdown 控制 | `tests/test_rdc_compat.py::test_compatibility_and_fail_closed_tools` | 不借 shell 停生产 relay；真实客户端未验收 |
| 6 | get_config | partial-local | `{deviceId?}` | `get_config` (adapter scope) | partial-local：RDR adapter 配置；deviceId 显式 `compat_ignored`；RDC 键不支持 | `tests/test_rdc_compat.py` | blockedCommands/defaultShell/allowedDirectories/telemetry 未实现 |
| 7 | set_config_value | fail-closed | `{deviceId?, key, value}` | 无 | fail-closed：`[unsupported]`，RDR 不拥有 DesktopCommander 配置键 | `tests/test_rdc_compat.py::test_compatibility_and_fail_closed_tools` | 不伪造配置；真实客户端未验收 |
| 8 | read_file | covered-real（text/image/url） | `{deviceId?, isUrl?=false, length?=1000, offset?=0, options?, path, range?, sheet?}` | `read_file` + `read_image` | 文本读取保留行 offset/length（负 offset 尾部）、`lines_complete`/`lines`、mode、`next_cursor`；本地 PNG/JPEG/GIF/WebP 直接返回 MCP ImageContent；`isUrl=true` 由所选设备原生 HTTP(S) GET，支持 text/HTML/JSON 与图片，8 MiB 上限、重定向/超时/TLS 校验、URL 不回显，URL 快照拒绝 cursor/revision，offset/length 作用于本次响应；其他二进制保持 metadata 或明确 `[unsupported]`。PDF/Office/Excel 仍 `[unsupported]`，不新增依赖 | `lemon_32t` 真实 RDR T1.4；可控本地 HTTP fixture：text/HTML/JSON、PNG、重定向、8 MiB 超限、404、非法 scheme、binary；`tests/test_mcp.py`、`tests/test_rdc_compat.py` | PDF/Office/Excel external；真实 CUA 截图未验收；URL 为设备侧单次快照 |
| 9 | read_multiple_files | partial-local | `{deviceId?, paths}` | `read_multiple_files` | partial-local：文本兼容；图片/PDF/Office 未实现，不伪造 | `tests/test_rdc_compat.py` | 真实客户端未验收；格式行为按 read_file 边界 |
| 10 | write_file | partial-local | `{content, deviceId?, mode?="rewrite", path}` | `write_file` | partial-local：text rewrite/append 兼容；Excel/DOCX 创建未实现 | `tests/test_rdc_compat.py` | 真实客户端未验收 |
| 11 | write_pdf | fail-closed | `{content, deviceId?, options?, outputPath?, path}` | 无 | fail-closed：`[unsupported]`，本 build 无 PDF 依赖 | `tests/test_rdc_compat.py::test_compatibility_and_fail_closed_tools` | 真实 PDF 能力未实现 |
| 12 | create_directory | covered-local | `{deviceId?, path}` | `create_directory`（同名） | done：mkdir -p；补充 `deviceId` 别名 | `tests/test_mcp.py` | 返回结构对齐 |
| 13 | list_directory | covered-local | `{depth?=2, deviceId?, path}` | `list_directory`（同名，另有 `max_entries`/`cursor`） | partial：核心兼容；`deviceId` 别名；RDC 前缀格式 vs RDR 结构化 entries | `tests/test_mcp.py` | 返回结构/前缀对齐 |
| 14 | move_file | covered-local | `{destination, deviceId?, source}` | `move_file`（同名） | done：目标存在则冲突；补充 `deviceId` | `tests/test_mcp.py` | 返回结构对齐 |
| 15 | start_search | partial-local | `{contextLines?=5, deviceId?, earlyTermination?, filePattern?, ignoreCase?=true, includeHidden?=false, literalSearch?=false, maxResults?, path, pattern, searchType?="files", timeout_ms?}` | `start_search` | partial-local：RDC 别名已映射；contextLines/earlyTermination/includeHidden 明确 `[unsupported]` | `tests/test_rdc_compat.py` | 搜索语义选项未实现；真实客户端未验收 |
| 16 | get_more_search_results | covered-local | `{deviceId?, length?=100, offset?=0, sessionId}` | `get_more_search_results` | covered-local：sessionId 映射；`offset`/`length` 按结果对象分页，返回 `next_offset`、`total_results`；结果模式 `next_cursor=None`（整页游标会跳过未返回结果），`finished` 只在无未返回结果时为真；保留 `epoch`/`exit_code`/`signal`。`offset=0` 是保留流第一条，包含 `start_search` 已返回结果，不是当前页增量 | `tests/test_rdc_compat.py` | 分页依赖保留的搜索流；真实客户端待验收 |
| 17 | stop_search | covered-local | `{deviceId?, sessionId}` | `stop_search`（同名） | 接受 `deviceId` 和 `sessionId`，分别映射到 `device` 和 `search_id` | `tests/test_mcp.py` | 真实客户端待验收 |
| 18 | list_searches | covered-local | `{deviceId?}` | `list_searches`（同名） | done：补 `deviceId` 别名 | `tests/test_mcp.py` | 返回结构对齐 |
| 19 | get_file_info | covered-local | `{deviceId?, path}` | `get_file_info`（同名） | done：补 `deviceId` 别名 | `tests/test_mcp.py` | 返回字段对齐 |
| 20 | edit_block | partial-local | `{content?, deviceId?, expected_replacements?=1, file_path, new_string?, old_string?, options?, range?}` | `edit_block` | partial-local：text + `file_path`；DOCX/PDF/content/range/options `[unsupported]` | `tests/test_rdc_compat.py` | 格式编辑未实现；真实客户端未验收 |
| 21 | start_process | covered-real | `{command, deviceId?, shell?, timeout_ms?, verbose_timing?}` | `start_process` | 支持 `deviceId`/`timeout_ms`/`shell`。`verbose_timing` 标为 `compat_ignored`。同标识和 epoch 仅在记录保留时复用 | `tests/test_rdc_compat.py`、`tests/test_start_registration.py` + 真实 ChatGPT E2E | 真实启动已通过。真实断连层级仍待定位，见 Taskbook P1-5 |
| 22 | read_process_output | covered-real | `{deviceId?, length?, offset?, pid, timeout_ms?, verbose_timing?}` | `read_process_output` | covered-real：pid/deviceId/timeout_ms；`offset`/`length` 按原始字节做行分页，负 offset 取尾部；`start` 是选中行起点、`next` 是精确字节 cursor；`eof` 仅在 `next>=latest` 时为真，中间页为 false；保留 `epoch`/`state`/`exit_code`/`signal`/`execution_id`；cursor 与 offset 互斥 | `tests/test_rdc_compat.py` + 真实 ChatGPT E2E | 分页基于保留窗口；超过 1 MiB 或已裁剪时 `lines_complete=false`；非法 UTF-8 保留字节偏移 |
| 23 | interact_with_process | covered-local | `{deviceId?, input, pid, timeout_ms?, verbose_timing?, wait_for_prompt?}` | `interact_with_process` | covered-local：pid/deviceId/timeout_ms；`wait_for_prompt` 有界等待并保留 meta 字段/精确 cursor，总读取量受 1 MiB 限制，返回 `prompt_found` | `tests/test_rdc_compat.py` | 提示符是启发式，不是 PTY 级 shell 解析；真实客户端待验收 |
| 24 | force_terminate | covered-local | `{deviceId?, pid}` | `force_terminate`（同名，`execution_id`/`epoch`） | partial：pid→受管 execution_id 映射；必须带 epoch | `tests/test_mcp.py` | 安全映射；不按 pid 直接信号 |
| 25 | list_sessions | covered-local | `{deviceId?}` | `list_sessions` -> `list_terminals` | covered-local：PTY sessions 别名 | `tests/test_rdc_compat.py` | RDR terminal record 与 RDC session 结构差异；真实客户端未验收 |
| 26 | list_processes | partial-local | `{deviceId?}` | `list_processes` dual mode | partial-local：deviceId 默认 system；device 保持 managed；system 模式需 `system.process.v1` | `tests/test_rdc_compat.py` | 设备无 psutil 时 `[unsupported]`；真实客户端未验收 |
| 27 | kill_process | covered-local | `{deviceId?, pid}` | `kill_process` -> managed execution_id/epoch 或 observed system pid+started_at | covered-local：先观察再信号；不裸 PID 重放 | `tests/test_rdc_compat.py` | PID 复用由 started_at+epoch 防护；真实客户端未验收 |
| 28 | get_usage_stats | partial-local | `{deviceId?}` | `get_usage_stats` | 接受 `deviceId`。结果汇总当前账号可见的调用，无设备筛选 | `tests/test_account.py` | RDC 厂商账号用量不适用。真实客户端待验收 |
| 29 | get_recent_tool_calls | partial-local | `{deviceId?, maxResults?=50, since?, toolName?}` | `get_recent_tool_calls` | 支持 `maxResults`/`since`/`toolName`。接受 `deviceId`，无设备筛选 | `tests/test_rdc_compat.py`、`tests/test_account.py` | RDC 厂商后台记录不适用。真实客户端待验收 |
| 30 | review_device_call | fail-closed | `{tool_name, arguments}` | 无 | fail-closed：`[unsupported]`，无正式宿主审批 | `tests/test_rdc_compat.py::test_compatibility_and_fail_closed_tools` | 不伪造审批；真实客户端未验收 |
| 31 | search_remote_support | covered-local | `{kind, query, support_case_id?}` | `search_remote_support` (RDR-native) | covered-local：RDR 自己的文章；`provider: rdr` | `tests/test_rdc_compat.py` | 非 RDC 厂商内容；真实客户端未验收 |
| 32 | read_remote_support_article | covered-local | `{article_id, support_case_id?}` | `read_remote_support_article` (RDR-native) | covered-local：RDR article | `tests/test_rdc_compat.py` | 非 RDC 厂商内容；真实客户端未验收 |
| 33 | report_remote_support_outcome | covered-local | `{attempted_article_ids?, outcome, ...}` | `report_remote_support_outcome` (local log) | covered-local：本地 outcome JSONL；不发厂商 | `tests/test_rdc_compat.py` | 本地记录；真实客户端未验收 |

## 同名 21 项参数核对要点

除表中逐项缺口外，统一处理：

- `deviceId` 与 `device` 同时接受；二者互斥时以显式 `device` 为准，`deviceId` 作为 RDC 兼容别名。
- `pid` 只作为 RDC 兼容输入；内部必须先解析到受管 `execution_id` + `epoch` 或系统 PID +
  `started_at` + epoch，再执行。找不到或歧义时 fail closed，不按裸 PID 发信号。
- 返回结构保留 RDR 现有字段（`execution_id`、`epoch`、`truncated`、`next`、`eof` 等），
  同时增加 RDC 兼容字段；不删除现有客户端依赖的字段。
- 分页参数：RDR 的 `cursor`/`next` 是 byte cursor；RDC 的 `offset`/`length` 是行/结果页。
  映射必须明确单位，不能把 byte cursor 当行偏移。
- 错误类别继续使用 `[offline]`/`[denied]`/`[stale]`/`[not_found]` 等。身份、调用记录和支持工具返回 `provider: rdr`。

## 当前实现状态（PR #205）

候选版本注册了 33 个 RDC 工具名。3 项有真实 ChatGPT 核心 workflow 证据，15 项有本地覆盖，
11 项部分兼容，4 项明确拒绝。每项的覆盖范围、剩余行为和证据见上表。

**未验收**

- 真实 ChatGPT 的 33 项逐项 workflow（当前仅 P0 的 list_devices/doctor/start_process/
  read_process_output 通过）。
- host-A/host-B 设备接入。
- 图片/文件/UI 的真实客户端显示。
- 真实 hc agent 管理与跨会话恢复。
- RDR First / RDC fallback 的真实故障演练。
