# Chief Thread 协作工作台与 ChatGPT Handoff — 实施与验收基线

状态：用户已确认产品方向并授权开始实现；主 Agent 独立验收后再决定合入/发布。
目标：减轻用户管理 Agent 的负担。用户在 ChatGPT 中讨论、构建/审核方案，直接交给 Chief，Chief 接管并持续组织 Agent；用户主要通过 Thread Chat 沟通、决策和复核。不是另一个 Kanban，不是手工填写研发任务。

## 1. 事实与范围
- 当前 repo /code/b/skill，用户级 Chief 独立研发目标已经有原生 Session/Profile。UI 的 Thread 映射现有 Goal/Profile，不创建平行事实源；项目/目录仅组织 Thread。
- 现有 Web 候选 65b9364 在 3713279 上提供 React/TS UI、Goal catalog、消息/decision API；origin/main d9a06f7 已含 3713279。现有创建表单强制 Goal/acceptance 并需要手工 start，必须替换。
- 另有 TS native runtime 迁移，由 chief-local-web / t1gd 管理（候选 t1gr 7982b45）。本次以现有 Web 候选为基线，复用已有 Store、Driver、消息/Ask/receipt 等，不重写 runtime，不合并/覆盖其他工作树；与 TS 迁移负责人对齐 API/语义、保持可移植。
- 不把 Rook Work/Kanban 作为 Chief 内部 UI；业务方案、Todo、交付记录继续由原项目权威源管理，Chief 引用。
- 已授权本次开发、测试及独立验收；不自动合入或发布生产，不接管未委托真实 Worker，不公开凭据或 launch capability。不得把 mock 当成功。

## 2. 已确认 UI（冻结交互，不再重新设计）
视觉：浅灰/白三栏、细分割线、深色正文、克制蓝色选中/链接、橙色待处理、绿色完成。沿现有产品 Slack/ChatGPT 式风格，无重复提示横幅、无巨型统计卡、无无依据百分比。左侧项目树固定约 240–280px，可折叠；中间 Chat 最大化，右侧 Agents 约 320–380px，可关闭，窄屏以抽屉/独立面板。截图对照以用户确认的 RDR Agent Search Chat 样式及 Chief Time 项目树为准。
- 左栏：全局概览；项目目录 Chief Time / Rook / DaVinci，各 Thread 一行标题、第二行 “2 个活跃 Agent · 2 个待处理”，右侧橙色数字 2 是待处理的 Agent 个数。项目旁 + 创建 Thread。选择 Thread；点击数字进入同一 Thread 并展开待处理 Agent 列表。保留活跃、无待处理、结束 Thread 的真实状态；已结束默认不打扰。
- 全局主控：按项目/Thread 紧凑列表，待用户处理优先；列出活跃 Agent 数、待处理 Agent 数、最新实质进展/更新时间、当前管理结论。点击进入 Thread，不能直接审批/复核。无需独立全局 Chief Runtime；不复制一套聊天/待办。
- 创建 Thread：不是立项表单。项目+ -> 空白 Chat（可选名称、关联已有文档/链接/会话/Agent）；无必填方案、验收文本、预设 Agent。初始讨论与创建不等于实施授权。可从已有方案或会话/Agent Handoff 创建/关联；方案是独立可打开的 Artifact，有真实引用，Chat 可继续讨论。空白 Thread 不凭空创建一个可执行 Todo；已有 Goal/Profile 可按原机制恢复。用户不必打开 shell 另行 start；Chief 自动启动/恢复或真实报告启动阻塞，不能假成功。
- Thread 主区：顶部标题、简短当前结论、活跃 Agent 数、突出待处理 Agent 数、右上 Agents 开关。默认 Chat，而非进度页面；用户与 Chief 消息像普通 Chat；保留历史时间、角色、Markdown/代码/表格/链接/附件；方案、报告、截图作为 Artifact；底部持续可用 composer（消息、附件/引用按现有真实能力），发送至同一 Chief model/runtime，而非 Worker 或另一个模型。无需每次选模型。可询问状态、追加要求、指派/接管、讨论方案；关闭 Web 不停止已有 driver。
- 待处理卡片出现在原 Chief Chat 消息现场（类似截图 RDR Agent Search：Chief 发“是否结束 t1fg 的当前会话？”、依据、建议、Agent、时间、批准正常退出/继续保留/其他答复）。支持批准、退回、其他自然语言回复等真实 Ask 选项。卡片不复制到右侧；保留原卡片与状态；答复成为用户消息，Chief 管理动作及真正送达/执行/失败回执接续 Chat。批准≠派发成功≠Worker 执行≠验收。失败保留可重试状态，过期/已处理不能重复执行。不得把所有已授权工作升级成用户 Ask。
- Agent 右栏：顶端待处理 Agent 列表（可折叠，点击顶部待处理入口自动展开），每项显示 Agent 名称/Runtime、问题简述、待处理原因及可选事项数；点击 Agent 展开 Agent 详情并定位主 Chat 原卡片；多事项可逐条定位。活跃列表可筛选；选中 Agent 显示 ID/Runtime、原生状态、Chief 管理结论、下一步、最近回执；Worktree/Branch/Session 等在详情折叠；已交付待退出和已结束分组，避免原生 idle/done 等同于交付完成。
- 进度时间轴：Thread 层级独立可切换视图（Chat 默认，不常驻大面积进度栏）；Chief 可在 Chat 回复中嵌入紧凑步骤清单（见用户的 MR !464 示例：最终审核与修复 -> 更新 MR + 报告 -> Multica 候选发布回测 -> 合入 main -> Rook 正式发布）。显示已完成/进行中/待执行/阻塞、当前步骤、负责人、证据、最后更新时间、剩余工作；更新计划顺序须保留历史，禁止把旧计划继续显示为当前计划。允许并行步骤，不硬编码统一阶段或计算虚假百分比。只有真实证据才能标为完成。
- 每 Agent 时间轴：右侧选中 Agent -> 管理事件时间线：收到任务/Chief 下发、Worker 回执、复核、阻塞、Ask、用户决策、实际发送与回执、恢复、交付、退出。可展开原始证据/receipt/commit；区分管理结论和 Runtime 原生状态；与主 Chat 引用同一事件，不把 raw trace 塞满 Chat。

## 3. 计数与状态（同一 projection）
待处理 = distinct Agent identity with unresolved user-facing Ask，按 Thread 去重、全局按真实身份/归属去重。单 Agent 2 Ask + 第二 Agent 1 Ask = 2 个待处理 Agent，而非 3。原生 idle/done 但等待用户确认仍计待处理；只有该 Agent 所有用户 Ask 已解决才减一。活跃 = 有未完成执行/管理责任（含等待用户决策）的 Agent；已验收且只待自动回收的无 Ask Agent 单独列待退出；若退出仍需用户确认，仍计活跃与待处理（待退出可重叠，不累加）。无法归属 Agent 的 Thread-level Ask 独立提示，不冒充 Agent 数。所有侧栏/全局/顶部/右栏使用同一 projection，同一快照；状态刷新不闪跳、不跨 Thread 泄露、历史不能复活已答复 Ask。

## 4. P0 ChatGPT -> Chief Thread，必须真实贯通
用户说“交给 Chief / 继续推进”即显式交办当前讨论；ChatGPT 经已验证的 RDC 在同一 Linux 用户环境调用标准本地 CLI/API，直接创建或关联 Thread，不要求手填表格。保留已有 native Goal/Profile/Chief start/driver、现有授权及消息队列，不用 hc send 裸文本绕过 durable Chat。
Handoff 载荷最小语义：稳定 source conversation/turn/request 标识（未提供原始 URL 时不伪造，调用方持久化来源 key）、project、目标/当前结论、用户明确授权及未决问题、原方案/报告/截图等 Artifact 引用（路径/URL/版本可校验）、当前进度/剩余工作、可选既有 Worker identity 及其授权范围。完整方案独立引用，不复制成创建表单或永久重复事实；只传与目标有关的讨论及增量，不传不相关对话/秘密。用户看到可打开的原方案，Chief Runtime 真实收到可消费上下文。
- 首次交办创建一个 Profile/Thread，启动或关联原生 Chief；以稳定 request ID 幂等，返回 thread/profile identity、可访问的真实稳定 deep link、接收/排队/送达状态及 message/receipt identity；不能把 queued 说成 delivered。不能暴露 auth token/URL capability；若需要登录，返回不含凭据的访问入口与真实状态。
- 同一 source 后续追加要求/查询进度/明确决策映射已有 Thread；重复请求不重复创建/派发；同 key 不同内容冲突须可见；不同 Thread 严格隔离，重启后映射仍在。已有 Agent 接管需校验 identity/原 owner/授权，不能重复启动或抢占未授权 agent。
- Web Chat 和 ChatGPT Handoff/追加共用现有消息路由与事件，不做两个对话账本；Web 实际呈现交办来源、Artifact、用户消息、Chief 首次回复/后续事件。CLI/API 可从 RDC 调用；支持查询明确状态。优先复用现有 CLI 语义，若缺入口新增最小 handoff/append/read 契约，记录调用说明和失败/恢复办法。
- 本期不做 ChatGPT UI 插件或第三方长时同步；ChatGPT 主动调用 RDC 即可。P0 交办必须成功；同 Thread 增量/查询至少验证一次。若 TS 迁移尚未合入，先在受控现有候选贯通，写清依赖和后续接口复用，不另起 runtime。

## 5. 交付与验收（由开发之外的主 Agent 实际验收）
A. UI 对照：以真实浏览器截图、可操作页面为证据。全局、空白创建、从 Handoff 创建、Thread Chat（含 composer）、待处理列表展开/点击定位、Chat 卡片处理、进度时间轴、单 Agent 时间轴、窄屏。默认 Chat 简洁；全局仅查看；不允许强填方案/验收或把审批放侧栏。用一套状态数据验证视觉、计数、筛选与真实状态，至少模拟 2 Agent/3 Ask 后在实际页面验证计数 2 -> 1 -> 0，回退/追加 Ask 和切换 Thread 后刷新一致，重复/失效/失败显示正确。明确 fixture 与实际运行结果。
B. 真实 ChatGPT/RDC -> CLI/API -> Thread：在隔离测试项目（不改现有生产任务）从独立用户 RDC shell 调用最终入口，交办一个无破坏的小目标（只读/生成临时交付物），附真实本地方案文件；捕获返回 Thread URL/ID、request/message ID、接收和实际送达回执、Chief native session 读到方案与约束并回复、浏览器主 Chat 内容。重复相同请求/重启/追加要求验证同 Thread、只执行一次；错误请求不创建半成品。若测试接管已有 Agent，用独立测试 worker，校验无重复启动和可恢复；不得仅测试 mock HTTP 或静态假回执。
C. 真实管理闭环：用同一个受控 Thread 让 Chief 下发、Worker 确认、产生需要用户决策的真实 Ask、主 Chat 处理、回执、实际工作恢复/修复并验收；完成后正确关闭测试 Worker（已有授权）和清理临时环境。原生菜单自动处理是另一专项；不阻塞本次已有 Ask/answer 管理能力，写明限制。不能把提交 MR 当产品验收。
D. 工程：遵守 AGENTS.md 与 chief-time SKILL.md，跑相关单测/API/E2E、typecheck/build；用独立 worktree，禁止 observer agent；主开发 pro_cc，真实问题立即修复，不加新抽象；提供 diff/commit/测试命令、真实截图、可访问预览、Handoff 使用说明、接收/送达证据和未完成项。先本地候选，不直接部署生产、合入或上传未脱密上下文。最终方案与报告按 repo to-pages 流程保存本地可审查产物；若需公开上传，仅经明确授权的脱密报告。
