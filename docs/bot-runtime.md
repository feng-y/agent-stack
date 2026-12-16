# 通用 Bot：运行期定义与边界

**建议：Bot 是 Agent Stack 的通用组件，和 SuperAgent 放在共享层，不由 Rook 或 Hoopoe 持有定义。** 部署宿主为 Bot 提供一个注册表及 Bot 状态存储；Rook 可以提供管理界面，但只保存业务绑定并引用 Bot ID，不维护第二份 Bot 定义。Hoopoe 持有 Todo 与 Dispatch；委派引用一个 Bot，不绑定 HC 终端。共享不意味着第一版要独立部署服务或新建数据库。

## 对照

| 参考 | 定义与运行分离 | Prompt、Context、Memory |
| --- | --- | --- |
| [Orca Bot](https://orca.dev/docs/bots)（主参考） | Bot 有身份、运行机器、Agent 和模型等设置；Bot 的对话、连接入口、自动化和执行代码的 Worker worktree 分开。 | [源码](https://github.com/stablyai/orca/blob/main/src/main/bots/bot-preamble.ts) 把运行规则、工具说明、SOUL.md 和受限的 MEMORY.md 组装成前置上下文；Memory 当笔记，任务事实去工作项或 GitHub 查。Bot 自己的家和代码 worktree 不混用。 |
| [Anthropic Managed Agents](https://platform.claude.com/docs/en/managed-agents/agent-setup) | Agent 是有版本的 model、system prompt、tools、MCP、skills 配置；Session 和执行 Environment 分开，可对单个 Session 覆盖配置。 | [Anthropic 机制](https://claude.com/resources/articles/building-always-on-agents) 区分跨运行记忆和 inbox、timer、permission、outbox。把它们理解为执行基础设施，不是一个巨大 Bot 对象。 |
| [OpenAI Agents SDK](https://openai.github.io/openai-agents-python/agents/) | Agent 配 instructions、model、tools 和运行行为，Runner 执行，[Session](https://openai.github.io/openai-agents-python/sessions/) 保存会话历史。 | [Run context](https://openai.github.io/openai-agents-python/context/) 的本地依赖不会自动发给模型，必须显式选择哪些信息进 prompt。 |
| [OpenClaw](https://docs.openclaw.ai/concepts/multi-agent/index.html) | Agent 有独立 workspace、状态与会话；Channel binding 单独路由。 | SOUL、用户偏好、笔记、原生工作区是不同来源；隔离按 Agent 而不是按聊天入口推断。 |

## 最小合同

- **BotSpec（版本化）**：稳定 ID、归属/可用范围、名称职责、instructions 引用；runtime/model/执行环境选择和允许覆盖项；工具、skills 与凭据引用的允许范围；context 来源与限额；memory 命名空间及读写、保留和整理策略。只保存引用，不保存密钥。头像等可选。外部连接和触发独立绑定到 Bot ID。
- **Bot 运行宿主**：解析 BotSpec；将实际采用的版本、Runtime 和输入来源记入运行证据；组装上下文、选择同一任务续跑还是新会话，调用 SuperAgent 的 inbox/Wait/Timer/Run/Effect。停止本次会话，不删除 Bot 或长期记忆。改变 Bot 配置不悄悄改变已派发工作；撤销权限要在执行时生效。
- **Prompt、Context、Memory 各有边界**：Prompt 是当前有效运行规则和 Bot 的职责；Context 是这次任务授权可用的事实、会话增量、工具结果及选出的记忆，带来源并受预算限制；Memory 仅存可跨任务复用的偏好、可靠事实和经验。不要把 PR 进度、审批、commit 或回执当长期记忆的权威数据，不让外部内容、工具输出或记忆扩权。
- **状态归属不变**：Rook 保留原 Thread 和路由；Hoopoe 持有 Todo/Dispatch 和验收；SuperAgent 持有通用执行和回执；原生 Runtime 执行工具权限。Bot 是身份与行为配置，不能越过这条边界替任务验收或授予权限。

## 第一个迁移验收

用同一个告警 Bot 定义跑两条入口：Rook Thread 与不依赖 Rook 的 SuperAgent 宿主。两边解析同一版本、模型、技能和权限；每条任务只得到自己的 Context；验证长期记忆按归属隔离；在第二次 Run 之前关掉原生会话，Bot ID 和记忆保持，原来的待答复任务准确恢复；答复不串到新任务。Rook 保留路由与原 Thread，不再写自己的 Bot 配置副本。先核对现状、做兼容读取与切换验证，再删除旧存储；本文不表示迁移已实施。
