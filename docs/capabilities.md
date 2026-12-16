# Agent Stack 能力归属与接入顺序

这是运行期分工与验收清单，不新增服务，也不把运行约束当成仓库开发规范。

## 运行期分层

| 层 | 组件及权威事实 | 不负责 |
| --- | --- | --- |
| 业务与协作入口 | **Rook Work** 持有 Channel、Thread、成员、用户输入和业务记录。把触发或答复路由给处理者，并把状态与证据显示在原 Thread。 | 不排 Worker、不维护第二套执行状态。只有显式路由才进入相应 Agent 或 Hoopoe；普通 Chat 保持独立。 |
| 处理者定义 | **Bot** 是通用 Agent 的配置实例：职责、可用工具、Runtime、记忆范围、触发与回报位置。Channel 可选绑定，系统也可固定路由或按需调用。Bot 可以直接借 SuperAgent 完成工作，例如告警诊断；研发任务显式交给 Hoopoe。 | 不为每种 Bot 编写执行器；配置不能授予超出用户或系统权限的操作。 |
| 研发任务控制 | **Hoopoe** 可以独立运行，也可以接 Rook Work。持有研发 Todo、派发关系、Worker/Worktree 绑定、验收要求和验收结论；选择下一步、批量退回、在终态关闭本任务拥有的临时进程。 | 不替 Rook 存一份 Thread，不自己重造通用 Wait、Timer 或重试。并发是可用资源，不是必须多 Agent。 |
| 持久执行 | **SuperAgent** 持有事件、Run、Wait、Timer、Effect、投递回执及其恢复状态；在产生副作用前检查应用提供的权威规则和授权，未知回执只核对、不盲重试。业务验收由调用应用判断。 | 不决定做哪个研发目标，不把模型输出当授权或把 Run 完成当 Todo 验收。 |
| 原生执行与传输 | **Codex / Claude Code 等 Runtime** 执行工具并守住原生权限与沙箱；**Herdr Tools** 定位和交互原生会话、取结构化证据；**RDR** 跨设备传输和恢复连接。 | 传输成功不是 Agent 已处理；三者不替上层授权、判定任务完成。 |

入口有两条正常路径：**Rook Thread → Bot → SuperAgent**；**Rook Thread 或独立入口 → Hoopoe → SuperAgent → Worker**。两条路共用底座，不要求 Rook 和 Hoopoe 通过对方才能执行。

Bot 定义与长期状态由共享 Bot 组件管理，Rook 仅绑定 Bot ID。详见 [Bot 运行期合同](bot-runtime.md)。

## 运行约束谁定义、谁执行

- **默认规则**：应用 Profile 定自己的运行策略，例如 Hoopoe 的并发上限、允许的执行环境和验收流程。Bot 配置只限定自身职责、触发和工具范围。
- **本次授权**：跟着 Todo 或 Bot 的本次工作保存，绑定目标、范围、确认人和有效期；Prompt 可以解释，不能扩大授权。有效权限取系统、应用、本次授权及原生 Runtime 的交集。
- **真正拦截**：Hoopoe 在派发前看 Worker 就绪和并发，在验收前核对证据；SuperAgent 在副作用执行或恢复前复查权限、确认状态和回执；原生 Runtime 最终执行工具权限。无证据时保留等待或未确认，不能默认放行。
- **状态不能混用**：Rook Thread 是业务记录；Hoopoe Todo 是研发验收状态；SuperAgent Run/Wait 是执行状态；Herdr 上的进程状态只是观测。一条 Ask 的答复由原入口回到原 Wait，续跑原任务；只有任务终态，Hoopoe 才关本任务的临时 Agent。

| 功能分类 | 归属及接入方式 | 当前判断 |
| --- | --- | --- |
| 任务入口、Bot、定时触发 | Rook Channel/Thread 持有业务上下文；Bot 配置职责和触发来源。Hoopoe 持有研发 Todo、派发和验收。通用事件接收、Timer、Wait、记忆和恢复用 SuperAgent，不为 Bot 再造执行器或任务记录。 | 保留已有入口。先完成一个真实任务闭环，再考虑新 Bot 场景。 |
| 工作区、依赖和环境就绪 | Worktree 的任务绑定、分支和清理由 Hoopoe 管。部署、依赖检查及读写能力检查归 SuperAgent 共享环境组件；检查必须落在同一 Worker、工作区、Runtime 配置和权限上下文。Herdr Tools 只负责在原生会话取得可证明的状态与回执。 | **优先补实际 Worker 的就绪检查。** 已有环境 doctor 不是 Worker 命令通过的证据。 |
| 并行、派发、等待、恢复 | Hoopoe 决定单人实现、独立复核或并行；SuperAgent 负责持久执行和恢复。Herdr Tools 提供结构化输入、自然输出、原生 Answer/Approve 及回执；RDR 只运送这些操作。 | 默认单 Worker。任务确实可拆才并行；不把赛马当默认，也不用加快空轮询来制造进展。 |
| 审核、批量退回、复验 | Hoopoe 复用现有 Todo、交付评审和制品记录：评论绑定仓库、被审 commit 与位置；一轮一次发回原 Worker。SuperAgent 保存并恢复派发结果。Rook 或 Hoopoe 页面都是同一评审记录的入口。 | **第二优先补同 commit 的批量退回。** 修完在新 commit 独立复验；旧结论只能作为历史证据。 |
| Ask、审批、完成与退出 | 原 Thread / Todo 显示该用户回答的选项。SuperAgent 持久化回答、唤醒原任务；Herdr Tools 负责向原生会话交付有据的 Answer/Approve。Hoopoe 区分已运行、待评审、已验收，并在任务结束后关闭本任务负责的临时 Agent。 | 不关闭 Ask 功能；收到答复不等于任务结束。只关闭本任务拥有的进程，不动用户长期会话。 |
| 观察、手机、远程 | Hoopoe / Rook 显示进展、待回答和证据，需要时打开原会话；Herdr Tools 读取指定轮次或阻塞；RDR 保证跨设备转发和断线后的安全恢复。 | 手机是同一任务的入口。回执未知不冒充已送达，也不盲目重发。 |

## 按一个真实研发任务接入

1. **先检查后派发。** 把最小验收命令写进准备步骤，例如只读 Git 核验。记录目标 Worker、工作区、Runtime 与检查结果。Worker 检查失败时给出原始原因，任务留在未就绪，Host 成功不代替它；可以在已授权条件下换执行环境，但不因此放宽沙箱。准备就绪后只发一次。
2. **绑定版本并一次退回。** 用一项真实改动验证：同一 commit 上两条审核意见打包送回同一个 Worker；回复和修复 commit 绑定；重复提交同一轮不再派发，新 commit 由独立检查者复验。没有证据不标记通过。
3. **回原任务，验收后退出。** 至少覆盖一次用户 Ask 答复，确认它续接原任务；模拟已确认派发后的 Host 重启，恢复原任务、接收结果且不重发。确认结果回到原 Thread / Todo；未验收不会提前完成，验收后仅关闭本次临时 Agent。

首轮指标只看四件事：无效派发数、用户催问次数、每轮重复投递数、能否用同一 commit 的证据判定验收。任何新能力先在上述链路找归属，不为 Orca 的一个菜单增加一套模型。

参考：[作者教程](https://docs.xaiwind.com/article/orca-beginner%27s-guide)、[Orca 工作区初始化](https://orca.dev/docs/model/orca-yaml)、[Orca Diff 批注](https://orca.dev/docs/review/annotate-ai-diff)。本仓约束见 [AGENTS](../AGENTS.md)、[共享环境](../superagent/environment/README.md) 和 [Hoopoe × SuperAgent](../hoopoe/docs/superagent-management-integration.md)。
