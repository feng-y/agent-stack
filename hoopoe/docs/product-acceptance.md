# 独立 Hoopoe：沿一个 Task 验收，不按页面数验收

| 环节 | 最少要能完成 | 不算通过 |
| --- | --- | --- |
| 安装、配置 | 同一 SHA 两机安装；识别本机/SSH 对端；三种执行入口；原生/Magpie 可选模型 | 暂存版本通过却称现用服务已升级 |
| 创任务 | 明确机器、标题、目标、验收、模板与执行范围；请求重试不得造第二个 Task；创建和启动分开 | 仅保存一段 Chat，或悄悄派发 Agent |
| 派发、监督 | 选择主控及角色入口；任务/阶段/Agent/Chat 各自独立；Rook 从已拉取的 origin/main 建自有 worktree、最多两名开发 Agent | 工作台颜色变绿当作执行回执 |
| 恢复 | 断线不判失败；找回同一实机会话或由明确证据续聊；未知 launch 不重发 | 另找 Runtime、换模型或新开会话补齐 |
| 交付 | 开发 → Review → Multica 上传评估 → 合入 → 主流量上线。Review、评估、合入绑同候选；生产确认对应合入 commit 的实际主流量 | 附件、批准、Multica 成功任一种被当成生产成功 |
| 历史、迁移、发布 | 迁移保留任务说明/时间/模板/阶段回执，目标端停住等核查；能按上一制品回退 | 数据库有收据但页面丢 Pipeline、回滚静默改用旧运行时 |

预演使用本地可控的 Forge、Multica 和主流量回执样本验证边界，不把样本宣称为实际在线发布。人工核验的外部评估和生产回执在产品中明确标为人工，不宣称 Core 已连接外部服务核对。开发执行权不等于合入/上线权。人的待决事项和 Agent 原生 Approve/Answer 是不同能力。

## Rook 强类型阶段证据

操作员用独立终端执行 hoopoe-cli --goal <task> pipeline-receipt work <stage> <json文件>，只生成回执，不执行外部操作；Chief 用 pipeline-set --status completed --evidence receipt:<id> 确认阶段。开发用自有工作树的实际 HEAD 和代码证据；Review 用 Core 已通过的独立 review id；Multica 用同候选上传和评估编号及回测证据；合入用 Core 确认的 exact-SHA merge action；生产用已合入 commit 对应的主流量回执、部署编号及独立报告。旧附件仍可查，但不再推进阶段。

归档格式 2 增加校验过的 Task 快照。读取格式 1 的老归档不改造任务、不补造 Pipeline；格式 2 不交给旧一版导入。发布与回滚前均应验证所用二进制支持归档和当前任务的 Runtime；不要用旧版本启动已绑定 Runtime 的新任务。
