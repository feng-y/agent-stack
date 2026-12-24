# Agent Stack repository guidance

Hoopoe owns goal supervision; Workflow owns workflow definitions, versions and runs; RDR owns remote transport; Herdr Tools owns the shared library and CLI. Independent Agent Skills live in [feng-y/skill](https://github.com/feng-y/skill).

## SuperAgent shared capability boundary

SuperAgent 是 [Always-on Agent Custom Build](superagent/README.md) 的通用实现。判断归属只看能力是否可以由其他 SuperAgent 使用场景复用，而不是是否首先由 Hoopoe 提出或验证。通用机制归 SuperAgent（Core 或其共享组件/适配器），Hoopoe、Rook 等应用通过公开契约消费，不互相依赖来复用通用能力。应用只拥有自己的业务事实、具体授权来源、策略、交互与宿主适配。共享能力缺失时优先补 SuperAgent 已有组件；应用中的临时兼容实现须明确迁移与退出路径，不固化第二套状态机或事实源。Review 时用不依赖具体应用的调用场景检查边界，具体划分以 SuperAgent README 的现有组件及验收契约为准。

## Workflow 边界

[Workflow](workflow/README.md) 是和 SuperAgent 平级的组件，用来替代 Hoopoe 的 Pipeline。Hoopoe 只启动它、校验登录、展示页面，不另存运行状态。新的流程能力写进 `workflow/`，不再加到 Hoopoe 的 `pipeline.py`。编译规则只有 `workflow/src/definition.ts` 一份，服务端和页面共用。Bots、Workflow 和 Hoopoe 以后迁到 Rook，新的业务逻辑一律写 TypeScript，页面用 React。`bot/web/`、`workflow/web/` 和 `ui/` 不引用 Hoopoe 的代码；接口、存储、地址和消息渲染由宿主传入（`hoopoe/web/src/host/apps.tsx`）。`hoopoe/src/chief_time/apps.py` 只做进程启动、登录校验和转发。

## 核心机制：先选实现，再写代码

适用于新增或改变任务监管、状态机、计时器、回执/重试、Runtime 生命周期、授权与交付等机制的语义。不适用于普通改样式、重构或有明确现有依据的小修。

1. **先核对成熟做法。** 优先复用仓库已有的对齐实现或共享组件；否则查适用的成熟产品、上游源码或官方文档。比如 Bot、Task、Runtime 优先核对 Orca；持久计时、回执和重试看工作流引擎。核对真实行为，不只对齐名称和界面。
2. **对得上就直接实现，不重复请示。** 在设计说明或 PR 中用几行写清「参考实现及依据 → 保留的关键语义 → 必要差异和理由 → 一个能区分对错的反例」。Review 先核对机制是否真对齐，再看实现与测试；只有绿灯、没有依据，不算通过机制 Review。
3. **没有把握，先问再定。** 如果查不到适用的成熟做法、多个方案在关键语义上冲突，或要偏离已确认的方案，先把已知事实、分歧、两三个可选做法和建议交给用户确定。只暂停该设计点，继续不依赖它的工作。不要把猜测先写进 Core，也不要为已授权的常规步骤加审批。

## Hoopoe 监管与计时器

等待归工作流引擎，判断归 Agent。任何涉及监管、计时器、唤醒或回执的变更，按 [监管验收约束](evals/chief-time/SUPERVISION-ACCEPTANCE.md) 做反例回归：真实回执驱动推进，兜底只核对，不占着 Agent 等待。不能仅用计时器准时、进程在线或最终状态正确证明没有排队。
