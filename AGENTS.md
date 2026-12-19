# Agent Stack repository guidance

Hoopoe owns goal supervision; RDR owns remote transport; Herdr Tools owns the shared library and CLI. Independent Agent Skills live in [feng-y/skill](https://github.com/feng-y/skill).

## SuperAgent shared capability boundary

SuperAgent 是 [Always-on Agent Custom Build](superagent/README.md) 的通用实现。判断归属只看能力是否可以由其他 SuperAgent 使用场景复用，而不是是否首先由 Hoopoe 提出或验证。通用机制归 SuperAgent（Core 或其共享组件/适配器），Hoopoe、Rook 等应用通过公开契约消费，不互相依赖来复用通用能力。应用只拥有自己的业务事实、具体授权来源、策略、交互与宿主适配。共享能力缺失时优先补 SuperAgent 已有组件；应用中的临时兼容实现须明确迁移与退出路径，不固化第二套状态机或事实源。Review 时用不依赖具体应用的调用场景检查边界，具体划分以 SuperAgent README 的现有组件及验收契约为准。

## Hoopoe 监管与计时器

等待归工作流引擎，判断归 Agent。任何涉及监管、计时器、唤醒或回执的变更，按 [监管验收约束](evals/chief-time/SUPERVISION-ACCEPTANCE.md) 做反例回归：真实回执驱动推进，兜底只核对，不占着 Agent 等待。不能仅用计时器准时、进程在线或最终状态正确证明没有排队。
