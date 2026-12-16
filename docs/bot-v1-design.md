# Bot v1 设计

Bot 是可寻址的执行身份。它独立于入口、研发委派、会话和终端。第一版做共享 Bot 组件，使用部署已有的 SuperAgent 存储，不新增服务，不迁移 Rook，也不把 Hoopoe 的工作流搬到底座。

## 配置与状态

```yaml
botId: example-review
revision: 1
ownerScope: example-team
instructionsRef: review@1
skillRefs: [review-check@1]
runtime:
  adapter: codex
  environmentRef: review-host
  capabilitiesRequired: [start, readResult]
tools:
  allow: [readRepo, runReadOnlyChecks]
context:
  sources: [taskInput, thisSession, botMemory]
  maxTokens: 8000
memory:
  namespace: example-review
  write: reviewed
```

示例仅说明字段，不是已实现接口。注册表按归属域管理可寻址的 Bot 和不可变配置版本；身份不随版本或 Runtime 变化。工具声明是上限，不能自行授予权限。环境、模型、指令和 Skills 用可核验引用；凭据不进配置文本。第一版不预设共享记忆，read-only 或人工审核写入即可；读不到可选记忆不阻止运行。不要把任务进度、审批状态或回执写进长期记忆。

每次任务持有自己的 `workRef`；业务方可传入原 Thread 引用，Hoopoe 可以传入 Dispatch 引用；Bot 只校验并关联，不维护 Rook 的 Thread 或 Hoopoe 的验收。SuperAgent 将 Run、Wait、回执与本次工作绑定。会话映射记录 Bot、工作、实际 Runtime 和原生会话 ID；永不按 Bot 名字或终端名字猜续接目标。

## 调用和运行

1. **提交**：调用方提交 `botId + workRef + eventId + taskInput + authorizationRef`。入口验证归属、任务绑定和授权范围。事件重投沿用原 ID，不能变成新委派。首次运行锁定 Bot 配置版本；收紧/撤销权限始终按执行时状态生效。
2. **准备**：适配器声明并报告本环境实际具备的能力，包括启动、原会话恢复、上下文传入、读回结果、原生 Answer/Approve。必需能力未通过就返回明确阻塞；不可用的能力不模拟成已支持。首轮只做能真实验收的最小子集。
3. **组装与执行**：用已解析的配置构造现有 SuperAgent `AgentDefinition`。Prompt 放可信运行规则和 Bot 职责；Context 按范围和预算选择本次工作、原会话与相关记忆。历史、外部内容、记忆均作为数据，不能扩权。适配器可以是原生 CLI，也可以是托管 Runtime；不要求每种 Runtime 用相同 SDK 或能力完全相同。
4. **等人和续跑**：需要人答复就挂起原 Wait；答案与原任务关联，先持久化再续跑。重启时优先恢复同 Runtime 的精确会话，没证据就标明不能续接。跨 Runtime 需要显式交接和新 Session，带最少的授权任务上下文与证据，不搬整段历史。首次版本不自动跨 Runtime 切换。
5. **回报与退出**：SuperAgent 给出本次 Run/Effect 的结果和回执；调用方判断业务交付。未知回执优先核对，不盲重发。退出只关闭这次任务拥有的临时会话，不删除 Bot、历史和记忆，也不关闭其他任务共用的进程。

## 第一刀与通过标准

先做**无 Rook 依赖的 CLI/调用入口 + 一种真实 Runtime + 一个只读 Bot**。同一个 Bot 开两个工作，注入各自不同的标记：运行版本可追溯，两个上下文不串；一个工作挂起等答复时另一个仍能运行；重启后原 Wait 只消费一次，结果回到原工作，无第二次派发。用实际 Runtime 的结果或接收端证据判定，不只看数据库显示局部成功。再补两个能发现假通过的检查：

- **配置固定、授权实时。** A 用 v1 先做一次受控只读操作，独立接收端计数为 1，然后 A 进入 Wait。发布只改标记的 v2，新的 B 用 v2 正常运行。撤销 A 的读授权、重启宿主并给 A 原 Wait 答复：A 仍使用原会话和 v1，只消费一次答复；A 发起一次新的相同读操作时，当前授权必须拒绝，接收端计数仍为 1。拒绝要在真正操作前证明，不能只看 Prompt 或 UI。如原生工具没有可用的执行前校验，只对经过中介的操作声明通过，原生路径记为不支持。撤权只限制未来动作。
- **缺必需能力不启动。** 断言不启动原生会话，也不发送输入。固定的是进行中的工作版本，不是要求复制 [Orca Home Chat](https://orca.dev/docs/bots) 的更新行为。

通过后再接第二个 Runtime，验显式交接；随后才让 Rook 用同一 Bot、Hoopoe 用同一 Bot 做委派。Rook 存储迁移、渠道编排、Bot 组队、后台自动记忆整理都不进第一版。

参考：[通用 Bot 实现对照](bot-runtime.md)、[Claude Managed Agents：Agent 定义与版本](https://platform.claude.com/docs/en/managed-agents/agent-setup)、[执行环境](https://platform.claude.com/docs/en/managed-agents/choosing-an-environment)。
