# Chief Time × Todos：以 Rook Kanban 为任务事实源的对齐方案

状态：v2，既定产品边界；2026-12-09 进入实现，最终产品验收尚未完成。当前设计优先于此前独立 Todo Store 的方案。
目标：用户只需交办研发目标，Chief 自主组织现有/新 Worker、监督、纠偏、独立验收，按授权完成交付；全部正式 Todo 建在 Rook Kanban，不新建看板或任务事实源。Chief Time 保持独立 pip/Skill/Herdr 产品。Todos 是唯一行为对标；不照搬其云平台。

## 证据与现状

- 用户提供 Todos 0.1.30 实测包（2026-12-09 11:55–11:59 北京时间）。analysis.md §2–5：本机 daemon claim step、约 30s 轮询、实测并发上限 6；Codex app-server thread/start+turn/start；每 conversation Worktree，MCP bridge，原生 context 恢复；SSH/RDR 操作目标机。不是自研 Agent Loop。服务端内部实现、完整 MCP schema 未取得。
- chief-prompts/system-0-8.md 与 system-1-8.md 一致，SHA256 bd04a0fb1cec774a4dc571fe4427785a6d7ebed203d2fa3112e9200d3f251132。L4–12 用户委托/自动 watch/同任务续接；L30 等待和 Topic Brief；L51 Topic；L53 watch 增量；L55 progress_note；L65 notice。Worker prompts/01a-platform-rules.md SHA256 551de0823aa301336d73c7fb6f68b7586954357d73f6ab0315cca0cf9da9446b，含 message_chief、message_todo、ask_user、独立 review、turn-end commit。原始包只在用户私有材料中使用，实例团队/凭据/具体任务不入仓。
- Chief Time 当前 4603931，正式安装 rc3，rc5 wheel 未含巡检修复；独立已评审修复 e1e655f、06bf7ed、0bc2c4e 尚未集成。107 项工程测试；原角色/11 场景×3 candidate Eval 门禁通过。真实试验 19 个 settled Wake、10 confirmed 动作、2/3 目标完成，外部 Mac 验收待处理、429 uncertain Wake。原始试验保留，不接管其他现存任务。
- Rook ec6a508：src/kanban.ts:418 create 支持 user+requestId 幂等、项目、创建者即 assignee；协作开关可使 reviewer 默认创建者；:462 saveDetails 按 revision 事务更新；:510 update 按状态及协作守卫；:552 activity(after)；:700 action 通过 requestId+hash、revision、服务端 actor/rights 及 transitionTask。:1453 kanbanApi 已暴露 GET/POST /api/kanban、GET/PATCH /:id/details、GET /:id/activity、POST /:id/actions、GET/POST /projects、/views。
- kanban-types.ts 状态 planning/todo/in_progress/done，reviewer/claimant/waitingOn/delivery、criteria/plan/priority/evidence。kanban-views.ts saveDetails 要求完整 metadata DTO，有现存长度限制。现有 rook-chat Skill（skills/rook-chat/scripts/rook-chat.mjs）只暴露 list/get/activity/claim/message/question/reply/deliver；使用既有 ClawSec SSO、expectedUsername 或受限 ROOK_TASK_TOKEN。Rook 与 Multica 共享数据；不得将 Multica 视作隔离测试库。已发现的 P0 Rook 侧缺口是客户端管理操作、版本读取/回执契约，而非缺少新数据库。

## 架构决策与责任边界

Rook Kanban = 唯一 Task 事实源：id、项目、标题、需求/Spec、验收、优先级、业务状态、验收人、交付活动、Task question/reply。Chief 不持有第二套业务状态，不开独立 Todo 管理页面。Herdr Todos 展示 Rook 事实+明确标记的 Chief 管理状态，链接真实 RK Task。
Chief Store = 持久管理控制面：用户委托范围/Topic/Memory、task reference (Rook origin/identity/id/revision)、事件游标、管理等待/执行关联、Wake/Step、动作账本/独立评审证据。沿用当前 SQLite 与外部动作 ledger；现有 todos 表可作为远端只读投影与 FK 锚点，字段不再是业务写入权威。任何可变缓存显示 freshness；远端失效时只读旧快照、禁止基于陈旧任务产生新效果。旧本地 Todo 保留历史，只能通过显式映射/导入到 Rook；不可自动批量建重复任务。
Rook board 状态沿用 planning/todo/in_progress/done；Chief 的 queued/waiting/review/recovering 是控制态，不增 Rook 状态枚举。Rook 协作启用后走既有 claim/question/reply/deliver/accept/return，不能用 PATCH 状态跳过验收。独立 Reviewer 的判定是验收证据，不等同于 Rook reviewer 本人授权；自动验收须用户已授权且 API 权限成立。
Rook 首选复用现有 rook-chat 标准脚本和认证，使用结构化 JSON；不复制 SSO、数据库客户端或全权 API 到 Worker。Chief/Worker 角色通过现有身份和委托做业务校验；Rook Task token 仅保持原来范围。不假设本地同 UID 是恶意进程隔离沙箱。
Execution = hc 已有会话接管 + 原生有限 Step（经真实 provider/resume/MCP 探针验证后才启用）。同一个 Wake/Action 语义；不另建 Step 状态库或另一个 Agent Loop。现有 pro_cc wrapper 未确认支持非交互参数，不能仅凭 CLI help 决定切换。
 
## 实施单元（顺序是依赖，不是强制每个任务走固定阶段）

A. 正式基线收敛：集成已评审 recovery/composer 两分支及巡检；在独立候选 checkout 统一回归、原角色 hash、旧 Profile schema 迁移、pip+Herdr 兼容。暂不接管真实生产任务。真实回放记录和本地代码验收不能替代 UI/主机恢复证明。

B. Rook 接入（最先关闭的依赖）
B1 Rook Agent 在独立分支审核并补齐 rook-chat 的 SSO 管理接口：listKanbanProjects、createTask、getTaskDetails、updateTaskDetails、确认规划/启用协作、acceptTask/returnTask，按必要范围补项目/订阅筛选。优先复用现有服务端 API；保留 revision/requestId、权利/错误/分页，禁止 Task token 扩权，禁止生产写入、数据库改动、部署。确认实际参数和返回 shape，focused tests；仅确有无法通过既有 API 保证的需求才提出服务端改动，另行审查。
B2 Chief task port：使用实际 rook-chat 安装资源、明确账号与项目，管理动作通过一处 typed/structured 调用入口。先使用稳定 operation ID 持久化 create intent → Rook POST → 得到 RK-ID → 读详情/版本 → 写完整 Spec/criteria → 读回核对 → 才允许派发。创建或响应丢失：同 requestId+payload 重试，不重复创建；PATCH details 无 requestId，不盲重试：按远端 readback 判定成功/冲突/不确定。Rook Task ID 为唯一业务键，local external operation receipts 不形成新 Task。
B3 Spec 契约：保存用户原话/来源、目标、验收、范围；Rook 原生详情/活动承载原话和更新记录。完整更新以现有详情 DTO 及 revision 为准；较长输入不能截断：先核实实际字段限制，必要时使用原生长活动或已授权 canonical Spec 证据链接，保留完整原文，写回可导航关联。若仍不能满足，Rook Agent 提出最小兼容服务端修复，不能自建长文本存储。修订与消息顺序：先确认 Rook spec revision，再向原 Worker 发送新 Spec/增量，不在旧版本上派发；并发冲突读回再判，旧评审失效。
B4 消费事件：按 Task id/activity after 游标持久化去重，补读 Task revision/详情以覆盖没有 activity 的写入；本地/远端不确定均显式标记。先用现有 API 增量轮询，只有测量证明不够才建设推送；用户无须等待模型才能看到 board。Task 问题/交付/验收回到 Rook，Chief 群聊只呈现关联记录与实际管理交互，不自动复制成第二套 Task 评论库。

C. Todos 行为与工具
C1 一次用户委托→确定 scope→新建/关联 Rook Task→选择现有 Agent 或启动 Worker；不要求 Human 预建每个 Todo。Chief 只能在实际用户授权下创建/修订/派发，scope 收窄不重复确认，不扩权。用 Rook 原生 question/reply 和 Chief 用户等待项区分真正 Human 决策、外部检查、执行失败。
C2 watch_todos/set_waiting/set_wake：已有 Inbox+Timer 增加显式等待条件、订阅/Topic 归属和过滤；不变巡检只记账、不唤醒、不刷群。重要失败/问题/真实交付唤醒；显式到期检查、用户输入、版本变更解除相应等待。progress_note/notice 是渲染投影，不删除原始事件或消息；未知 action 永不盲重发。
C3 Chief/Worker MCP 工具面复用 Store/task port/action ledger（本地 stdio，远程 Worker 使用既有可验证 hc/SSH transport；先证明身份、消息关联和结果重试）。只暴露该角色实际支持的能力。复制已捕获的通用 Chief/Worker Prompt，原文快照私有留存；机械分离实例专属数据、绑定真实工具，任何变化必须通过冻结 Eval；不把原文中未实现工具冒充已支持。完整工具 catalog 来自实际 schema，不手写虚假接口。
C4 Topic=独立会话/方向 Brief/关注任务/事件归属；Charter、Memory 共享，按需注入，保留用户授权与原始引用。基于已持久化的事件 cursor 生成 Since last turn，不每轮强制加载所有历史。先利用当前 Profile 可迁移的隔离能力，持久 Topic 时只加必要归属字段。

D. Step 执行与恢复（依赖真实探针，非前置重写）
- 先以当前 hc backend 验证 B/C 的产品行为。对现有 Claude Code、Codex 原生 Step 进行同 provider、同任务对照，比较 headless/SDK/app-server 的 session resume、MCP、事件结束、错误/重试、工具权限、实际费用/耗时。Claude/Codex 未证明的兼容性单列，不把 pro_cc 假设为通用 argv。
- 选择通过实际证据的最小原生接口。Step 用现有 Wake claim+generation+action ledger；同 Topic 一次 Chief Step，结束后释放执行槽，不等其他 Worker；Worker 保持真实 worktree/native context。机器、Runtime、model/preset/并发配置明确来源，未知不可用。
- 保留 hc 已有会话接管，避免强迫迁移日常 Agent；重启、429、掉线、身份替换分别诊断。失败不等于完成、不以重发代替恢复。GitLab 按现有 SHA/CI/独立 review guard 及授权合入；不引入新的 Git 平台。

## 多轮 Review / 准入判据

R1 产品：只按 Todos 实测/原文的用户行为对齐；确认 Rook Kanban 为唯一需求源；真实用户不需预登记三个任务。排除其他产品新增项。
R2 架构：复用 Rook API、rook-chat、hc、SQLite ledger；检查跨系统事务边界、远端 revision 冲突、身份和授权、失败与未知、长 Spec、旧 Profile 迁移；拒绝双向同步双写。Rook Agent 对 B1 进行独立源码复核并交付接口清单，若有根本缺口回到方案修订。
R3 可执行性：冻结真实可观察的验收，不以命令/模型口述代替证据；保留现有 Prompt gate，扩展评估后再修改角色。阶段独立可发布，B1 可在接口审核通过后先实现；B2/C/D 不因 B1 通过自动宣称验收。
 
## 验收

- Rook 契约：现有 Rook test harness/隔离 fixture 完成 create 同 ID 重试、完整详情读写、旧 revision 拒绝、分页增量、权限/任务 token 不扩权、question→reply、deliver→return→重交付→accept，板上只有同一 RK-ID；403/409/网络丢失不产生假成功。受限真实环境只读核验，写入使用明确授权的测试目标，不碰当前 Rook/Multica 生产任务。
- 真实研发：一个原始用户目标含至少两项可独立交付问题；不预建 Todo/Worker。Chief 创建真实 Kanban 卡片、派发、处理运行中的主动求助、依据实际失败修正、独立 Reviewer、回写真实证据并在已授范围内完成。第二个 Topic/另一个 Worker 不被错误唤醒。验收使用实际 git diff、test、MR/CI 或明确测试仓库及 Rook activity，不使用固定字符串作为主要证明。
- 逆向：响应丢失、用户修改 Spec、Worker 退出、更换 Chief Session/进程、跨主机断连、429、重复轮询；不重复创建/派发/合入，不将不可达认定死；blocked 等待无有效事件不调用模型，输入可续接。需要用户决策的才请求用户；真实外部验证未完成保留未验收。
- Eval：原始角色 hash 与每个新增工具/绑定版本绑定；现有 11 场景继续通过，加入 Rook creation/Spec update/authority/Topic routing/quiet wait/MCP/Step resume 场景。预注册基线、评分、三次隔离复测、实际工程 evidence；不把单次真实回放归因成模型能力提升。

验收顺序：A（集成候选）与 B1（独立 Rook 缺口开发）可并行；B2/B3/B4→C→D。每个阶段交付代码、真实证据和剩余边界，最终独立审核再进入部署。未经用户明确授权不推送、合入或部署，不使用真实业务 MR 做破坏性测试。


## 2026-12-09 接手复核与执行边界

- Rook MR !412 已合入，远端 main f7e37738efc9629434815b2cee06cbbe2c597511 包含 352d599；不重新开发 B1。发布版本仍需核实。实际脚本通过 JSON stdin，create/action UUID、详情完整 DTO 与 revision，读回确认；Task Token 不扩权。
- 产品 review：正式 Rook 任务必须先创建或关联后管理，用户只交办目标；旧本地记录仅历史兼容，不自动导入。原始 Todos ZIP 在本轮尚未取得，既有原文和 Eval 维持不变，不声称新 Prompt 对齐已验证。
- 架构 review：区分 Rook revision/业务状态与 Chief 控制 revision/等待；所有作用于远端任务的派发和验收均检查最新远端事实。沿用既有 SQLite、动作回执、hc/rook-chat；不新增同步服务。保留未确认创建与 PATCH 结果、显式拒绝超长内容或采用可导航的完整 Spec 权威链接。
- 可执行性 review：独立修复集成 5c1c3eb、4398c95、2b63196；113/113 回归及原角色门禁通过。先发行/安装 RC6，再用隔离真实 API 和至少五个多项目真实研发目标验收 B/C；故障、版本变化、等待过滤、独立 review 与 Rook 回写必测。不得以 mock 或固定字符串冒充真实交付。D 依赖 B/C 产品闭环后实测 native Step，不提前引入 loop。
