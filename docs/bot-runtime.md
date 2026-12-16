# 通用 Bot：运行期定义与边界

**建议：Bot 是 Agent Stack 的通用组件，和 SuperAgent 放在共享层，不由 Rook 或 Hoopoe 持有定义。** 部署宿主为 Bot 提供一个注册表及 Bot 状态存储；Rook 可以提供管理界面，但只保存业务绑定并引用 Bot ID，不维护第二份 Bot 定义。Hoopoe 持有 Todo 与 Dispatch；委派引用一个 Bot，不绑定 HC 终端。共享不意味着第一版要独立部署服务或新建数据库。

## 对照

| 参考 | 定义与运行分离 | Prompt、Context、Memory |
| --- | --- | --- |
| [Orca Bot](https://orca.dev/docs/bots)（主参考） | Bot 有身份、运行机器、Agent 和模型等设置；Bot 的对话、连接入口、自动化和执行代码的 Worker worktree 分开。 | [源码](https://github.com/stablyai/orca/blob/main/src/main/bots/bot-preamble.ts) 把运行规则、工具说明、SOUL.md 和受限的 MEMORY.md 组装成前置上下文；Memory 当笔记，任务事实去工作项或 GitHub 查。Bot 自己的家和代码 worktree 不混用。 |
| [Anthropic Managed Agents](https://platform.claude.com/docs/en/managed-agents/agent-setup) | Agent 是有版本的 model、system prompt、tools、MCP、skills 配置；Session 和执行 Environment 分开，可对单个 Session 覆盖配置。 | [Anthropic 机制](https://claude.com/resources/articles/building-always-on-agents) 区分跨运行记忆和 inbox、timer、permission、outbox。把它们理解为执行基础设施，不是一个巨大 Bot 对象。 |
| [OpenAI Agents SDK](https://openai.github.io/openai-agents-python/agents/) | Agent 配 instructions、model、tools 和运行行为，Runner 执行，[Session](https://openai.github.io/openai-agents-python/sessions/) 保存会话历史。 | [Run context](https://openai.github.io/openai-agents-python/context/) 的本地依赖不会自动发给模型，必须显式选择哪些信息进 prompt。 |
| [OpenClaw](https://docs.openclaw.ai/concepts/multi-agent/index.html) | Agent 有独立 workspace、状态与会话；Channel binding 单独路由。 | SOUL、用户偏好、笔记、原生工作区是不同来源；隔离按 Agent 而不是按聊天入口推断。 |

| [Nous Hermes Agent](https://github.com/NousResearch/hermes-agent/blob/main/website/docs/user-guide/profiles.md) | Profile 隔离配置、凭据、技能、会话、记忆和 Gateway 状态；消息平台的 Bot 账号是入口，不等于 Profile。 | 保留稳定身份和隔离边界。不要因此把一个 Bot 绑定到一台机器或一个渠道。 |
| [Fei-Craft DS Bot](https://github.com/Fei-Craft/DS-Bot/blob/main/ds-bot/README.md)（基于 DeepSeek Harness 的开源项目） | Bot 有独立或外接 CLI 的运行形态；委派有跟踪、提问回传与结果回传。外接 CLI 的原生能力不能假定与内置模式等价。 | 将 Bot、群、团队记忆分开，保留来源；固定会话片段的记忆前缀，新增内容用后续更新。借鉴范围和来源，第一版不默认全团队共享或每轮写记忆。 |
| [w01fb0ss/PiBot](https://github.com/w01fb0ss/PiBot) 与 [Charlisim/pi-bot](https://github.com/Charlisim/pi-bot) | 前者是以 Pi 为核心的桌面多 Bot 产品，每个 Bot 配角色、模型、技能、权限等；后者是 Pi 内的团队扩展，直接/频道会话通过公开 resume RPC 续接。 | 两个不同项目。Pi 是可选 Runtime；同名框架不代表它们有同一个身份、权限、上下文或 Memory 合同。 |
| [xAI Grok Bot](https://grok.com/news/designing-grok-bot) | 将 Bot 作为持久身份，和 Chat、一次性 Prompt、Skills、Routines、产物拆开；公开资料称 Bot 自带运行环境和工具。 | 借鉴身份和交互边界；公开产品资料不能证明内部存储、Prompt 优先级、回执保证或进程级常驻方式。 |
| [Letta / LettaBot](https://docs.letta.com/v1-sdk/concepts/stateful-agents) | Agent 状态独立于聊天入口和任务执行环境；LettaBot 是接入方式之一。 | 显式记忆块与历史分开，共享块需明确挂载。借鉴可见范围，不默认所有房间共用 Memory。 |
| [NanoClaw](https://github.com/nanocoai/nanoclaw) | Agent 组的工作区和 instructions 隔离，每会话容器只挂载授权路径。 | 借鉴按会话验证文件与工具边界；不把聊天入口当信任边界。 |
| [ZeroClaw](https://github.com/zeroclaw-labs/zeroclaw) | 可配置的单二进制 Agent Runtime，带 Gateway、渠道、工具和内置记忆能力。 | 供比较执行宿主/适配器能力，不从该定位推导统一 Bot 管理对象。 |

## 扩展对照后的实现取舍

1. 用户选的是稳定 Bot；Dispatch 记录这次委派及其 Bot 版本；运行记录单独记实际 Runtime、Session、权限和目标环境。更换 Runtime 时要区分**同 Runtime 恢复**与**跨 Runtime 新建 Session 并显式交接**。对工具、上下文注入、原生 Answer/Approve 和精确回执逐项声明适配能力；缺能力就明示并阻止依赖它的派发。
2. Prompt 放版本化职责和运行规则；本轮 Context 按授权和来源选入；Memory 默认按 Bot 与所有者隔离、保留来源。明确共享才可跨 Bot；实时权限撤销不能靠等 Prompt 或记忆刷新。
3. Bot/Session/Run/Worker 进程均可观测，但生命周期独立。结束一次运行只关本次拥有的进程；Bot 是否常驻是调度和部署策略，不是 Bot 定义的必要条件。Bot 之间的委派走现有 Dispatch 与回执，不先建设独立群聊编排设施。

## 最小合同

- **BotSpec（版本化）**：稳定 ID、归属/可用范围、名称职责、instructions 引用；runtime/model/执行环境选择和允许覆盖项；工具、skills 与凭据引用的允许范围；context 来源与限额；memory 命名空间及读写、保留和整理策略。只保存引用，不保存密钥。头像等可选。外部连接和触发独立绑定到 Bot ID。
- **Bot 运行宿主**：解析 BotSpec；将实际采用的版本、Runtime 和输入来源记入运行证据；组装上下文、选择同一任务续跑还是新会话，调用 SuperAgent 的 inbox/Wait/Timer/Run/Effect。停止本次会话，不删除 Bot 或长期记忆。改变 Bot 配置不悄悄改变已派发工作；撤销权限要在执行时生效。
- **Prompt、Context、Memory 各有边界**：Prompt 是当前有效运行规则和 Bot 的职责；Context 是这次任务授权可用的事实、会话增量、工具结果及选出的记忆，带来源并受预算限制；Memory 仅存可跨任务复用的偏好、可靠事实和经验。不要把 PR 进度、审批、commit 或回执当长期记忆的权威数据，不让外部内容、工具输出或记忆扩权。
- **状态归属不变**：Rook 保留原 Thread 和路由；Hoopoe 持有 Todo/Dispatch 和验收；SuperAgent 持有通用执行和回执；原生 Runtime 执行工具权限。Bot 是身份与行为配置，不能越过这条边界替任务验收或授予权限。

独立实现先按 [Bot v1 设计](bot-v1-design.md) 验收，通过之后才进入以下迁移。

## 第一个迁移验收

用同一个告警 Bot 定义跑两条入口：Rook Thread 与不依赖 Rook 的 SuperAgent 宿主。两边解析同一版本、模型、技能和权限；每条任务只得到自己的 Context；验证长期记忆按归属隔离；在第二次 Run 之前关掉原生会话，Bot ID 和记忆保持，原来的待答复任务准确恢复；答复不串到新任务。Rook 保留路由与原 Thread，不再写自己的 Bot 配置副本。先核对现状、做兼容读取与切换验证，再删除旧存储；本文不表示迁移已实施。
