# Bot v1 设计

Bot 是可寻址的执行身份。它独立于入口、研发委派、会话和终端。第一版做共享 Bot 组件，使用部署已有的 SuperAgent 存储，不新增服务，不迁移 Rook，也不把 Hoopoe 的工作流搬到底座。

## Orca 兼容合同

以 Orca 的 [Bot record](https://github.com/stablyai/orca/blob/main/src/shared/bots/bot-record-schemas.ts)、[launch 配置](https://github.com/stablyai/orca/blob/main/src/shared/bots/bot-launch.ts) 和 [Bot Home](https://github.com/stablyai/orca/blob/main/src/main/bots/bot-home.ts) 为基线。不是只借概念：兼容子集保留字段名、文件名和语义。Orca 内部存储全量兼容、导入导出是否可双向运行，要分别验证，不能由相同字段名推断。

| Orca 项 | 初版处理 | 必须不同或暂不接的原因 |
| --- | --- | --- |
| `id`、`name`、`avatar`、`paused` | 原字段保留；`id` 是已安装实例的稳定身份；暂停不接新工作，不等于取消已在途工作 | 导入时如果 ID 已属于另一个实例，明确报告冲突；不得覆盖或悄悄重命名 |
| `folder`、`SOUL.md`、`MEMORY.md`、`memory/` | 保留安全目录名与相对布局；兼容子集内文件内容不重写；角色指令和记忆分开加载，记忆不能授予权限 | 不写 Orca 应用数据库，不接管原目录；宿主安装路径和 `folderWorkspaceId` 不能跨安装复用 |
| `agent`、`launch.model`、`launch.options` | 按原名保留；原生默认仍是默认；适配器校验显式设置，不悄悄代换模型或选项 | 未安装 agent 或显式选项不可用时，报告待绑定或不支持 |
| `hostId` | 保留 Orca-local 的输入含义，导入由部署方显式绑定实际执行机 | 当前 Orca Bot schema 的 hostId 是本机常量，不是跨机可复用的主机标识；执行机引用留在部署绑定，不改写 Orca 字段 |
| `skillProjects`、`projectId` | 保留项目及 Skill 绑定的导入意图，确认本地项目映射后按原格式加载 Skill | 项目 ID、仓库授权与本机安装相关，不能按同名猜，也不把原权限带过来 |
| `permissionMode`、`members`、`shares`、connector、Google/MCP/项目 secret grants | 保留模式或绑定意图；在新宿主单独重绑账号、身份和授权，不能直接生效 | Orca 和 Rook/Hoopoe 的账号、租户及授权域并不相同；默认不继承、不扩权 |
| Home Chat 和工作会话 | 同一个 Bot 可有自己的 Home Chat，也可接受独立工作；新工作在其原 Thread/Dispatch 回报 | Orca 的 `chatSessionId`、历史、在途 Wait/回执不跨宿主导入：没有原会话所有权和执行证据，不能据此续跑或重复投递 |
| Automations / Connectors / UI | 保留可识别触发条件和回报目标的意图；未接能力列入缺口，计划迁入后先暂停 | 防止新旧两边同时跑或错发；调度接现有 SuperAgent，入口接各宿主；不复制 Orca UI 状态 |

最小兼容口径：给一份真实 Orca 样本，先只读列出 **原样保留 / 需重绑 / 不支持** 三类；有不认识的字段就列缺口，不静默丢弃，不把原记录、凭据或原生会话原样写入目标。只对已映射的兼容子集承诺往返等价。自动化暂停、用户先看迁移计划，沿用 [Orca 导入流程](https://orca.dev/docs/bots/import)；这份流程文档不是 Orca 提供通用导出协议的证据。

Agent Stack 新增内容放在宿主或执行层：归属域、权限引用、执行机绑定和策略由宿主提供，`workRef`、`eventId`、执行配置版本和回执由调用与运行记录持有，不要求用户重写 Orca Bot。普通 Home Chat 的 agent/model 设置可随 Orca 在后续消息使用新设置；仅 Hoopoe 已接单的 Dispatch 固定一次执行定义和会话身份，为了重启后能继续同一工作并解释结果。撤权即时检查，不随定义固定。

## 配置与状态

下面是兼容子集示意，不是完整 Orca 数据库存储，也不是已实现接口：

```yaml
id: example-review
name: Example Review
folder: example-review
avatar: null
paused: false
agent: codex
launch:
  options: {}
```

该 Bot 的角色与记忆按兼容目录布局放置。项目、执行机、上下文预算、受控工具、记忆写策略、能力要求是宿主配置或派单约束，不是导入 Bot 的必填字段。注册按归属域解析身份；凭据不进配置文本。工具声明是权限上限，不能自行授予权限。任务进度、审批与回执不写进长期记忆。

每次任务持有自己的 `workRef`；业务方可传入原 Thread 引用，Hoopoe 可以传入 Dispatch 引用；Bot 只校验并关联，不维护 Rook 的 Thread 或 Hoopoe 的验收。SuperAgent 将 Run、Wait、回执与本次工作绑定。会话映射记录 Bot、工作、实际 Runtime 和原生会话 ID；永不按 Bot 名字或终端名字猜续接目标。

## 调用和运行

1. **提交**：调用方提交 `botId + workRef + eventId + taskInput + authorizationRef`。入口验证归属、任务绑定和授权范围。事件重投沿用原 ID，不能变成新委派。已接单的 Dispatch 首次运行锁定执行定义版本；收紧/撤销权限始终按执行时状态生效。
2. **准备**：适配器声明并报告本环境实际具备的能力，包括启动、原会话恢复、上下文传入、读回结果、原生 Answer/Approve。必需能力未通过就返回明确阻塞；不可用的能力不模拟成已支持。首轮只做能真实验收的最小子集。
3. **组装与执行**：用已解析的配置构造现有 SuperAgent `AgentDefinition`。Prompt 放可信运行规则和 Bot 职责；Context 按范围和预算选择本次工作、原会话与相关记忆。历史、外部内容、记忆均作为数据，不能扩权。适配器可以是原生 CLI，也可以是托管 Runtime；不要求每种 Runtime 用相同 SDK 或能力完全相同。
4. **等人和续跑**：需要人答复就挂起原 Wait；答案与原任务关联，先持久化再续跑。重启时优先恢复同 Runtime 的精确会话，没证据就标明不能续接。跨 Runtime 需要显式交接和新 Session，带最少的授权任务上下文与证据，不搬整段历史。首次版本不自动跨 Runtime 切换。
5. **回报与退出**：SuperAgent 给出本次 Run/Effect 的结果和回执；调用方判断业务交付。未知回执优先核对，不盲重发。退出只关闭这次任务拥有的临时会话，不删除 Bot、历史和记忆，也不关闭其他任务共用的进程。

## 第一刀与通过标准

先做**无 Rook 依赖的 CLI/调用入口 + 一种真实 Runtime + 一个只读 Bot**。同一个 Bot 开两个工作，注入各自不同的标记：运行版本可追溯，两个上下文不串；一个工作挂起等答复时另一个仍能运行；重启后原 Wait 只消费一次，结果回到原工作，无第二次派发。用实际 Runtime 的结果或接收端证据判定，不只看数据库显示局部成功。再补两个能发现假通过的检查：

- **配置固定、授权实时。** A 用 v1 先做一次受控只读操作，独立接收端计数为 1，然后 A 进入 Wait。发布只改标记的 v2，新的 B 用 v2 正常运行。撤销 A 的读授权、重启宿主并给 A 原 Wait 答复：A 仍使用原会话和 v1，只消费一次答复；A 发起一次新的相同读操作时，当前授权必须拒绝，接收端计数仍为 1。拒绝要在真正操作前证明，不能只看 Prompt 或 UI。如原生工具没有可用的执行前校验，只对经过中介的操作声明通过，原生路径记为不支持。撤权只限制未来动作。
- **缺必需能力不启动。** 断言不启动原生会话，也不发送输入。固定的是进行中的工作版本，不是要求复制 [Orca Home Chat](https://orca.dev/docs/bots) 的更新行为。

另取一份脱敏的真实 Orca Bot record 和 Home 作为迁移验收样本：字段、角色与记忆在兼容子集往返等价；另造冲突 ID、无效 launch 选项、未绑定账号和处于开启状态的 automation，分别证明不覆盖、不降级、不继承授权、不触发任务。只有这个范围实际跑通后才声明兼容。

通过后再接第二个 Runtime，验显式交接；随后才让 Rook 用同一 Bot、Hoopoe 用同一 Bot 做委派。Rook 存储迁移、渠道编排、Bot 组队、后台自动记忆整理都不进第一版。

参考：[通用 Bot 实现对照](bot-runtime.md)、[Claude Managed Agents：Agent 定义与版本](https://platform.claude.com/docs/en/managed-agents/agent-setup)、[执行环境](https://platform.claude.com/docs/en/managed-agents/choosing-an-environment)。
