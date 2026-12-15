# Agent Stack 能力归属与接入顺序

这是实现分工和验收清单，不是新增服务清单。沿用现有链路：**Rook Work Thread 或 Hoopoe 接收任务 → Hoopoe 确定目标、授权范围与验收条件 → SuperAgent 持久执行 → Herdr Tools 与原生会话交互，跨设备时经 RDR → 结果回到原任务。**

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
