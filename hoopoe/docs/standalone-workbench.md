# Hoopoe 工作台 V3：独立部署

Mac 和 Linux 使用**同一 SHA、同一制品**。Linux 作为任务所属机器，Core 持有 Task、Pipeline、运行历史及回执。Mac 启动自己的本地 Core 和 Web，既查 Mac 本机任务，也能复用已授权的 SSH 别名查询 Linux。纯观察的 Mac 不需要 Codex、Claude Code 或 Herdr；任务实际执行侧沿用已有运行环境。无需 Rook。

## 构建与安装

准备 Node >=22.20 <23、Python >=3.10（含 venv）；构建机器还需 Web/Core 已锁定的依赖及 setuptools/wheel。构建不含 Node/Python 本体，也不覆盖系统已有 CLI 或 Skill。

```sh
scripts/build-hoopoe-workbench.sh /tmp/hoopoe-dist
# 验证发布方传来的校验值，再安装。先并排安装，成功后才切换 current。
python3 install-hoopoe-workbench.py install hoopoe-workbench-<sha>.tar.gz --sha256 <sha256>
python3 install-hoopoe-workbench.py activate <完整 Git SHA>
```

升级重复 install → activate；回滚 activate 到上一个保留 SHA，再按原启动方式重启。用户数据、SSH 配置、机器身份和 Agent 不属于制品，也不跟着切换。两个前缀必须使用同一个用户数据目录。**不要求切换在跑的 driver 或 Agent**；对接之前先确认现有服务使用哪个目录。

Linux 只需把 `current/bin/hoopoe-core` 作为 SSH helper，不要开放 Web 端口。Mac 的本地工作台：

```sh
export HOOPOE_WORKBENCH="$HOME/.local/share/hoopoe-workbench/current"
export HOOPOE_CORE_HELPER="$HOOPOE_WORKBENCH/bin/hoopoe-core"
"$HOOPOE_WORKBENCH/bin/hoopoe-cli" serve --port 8765
```

用终端生成的本机启动链接，将 `?machine=local` 加在 `#cap=…` 前，首次打开后从「设置」切机器。不分享带启动能力的链接。服务器仅监听 loopback。Linux 每台机器先用所属用户的 `hoopoe-cli core-peer-id` 读取/初始化身份；Mac 用 `hoopoe-core add KEY LABEL SSH NODE ABSOLUTE_CLI` 注册，`ABSOLUTE_CLI` 指向 Linux 的 `current/bin/hoopoe-core`。SSH 别名及主机密钥必须已经配置，不放宽验证。

## Pipeline 和历史

新 Task 创建时固定 Pipeline 模板版本；通用模板是默认值，可在 Core 服务/CLI 环境设置 `HOOPOE_DEFAULT_PIPELINE=rook-delivery@1` 只影响随后创建的任务，或 handoff JSON 显式填写 `"pipeline":"rook-delivery@1"`。重复交办不会替换已有绑定。旧任务仍可查看，不按项目名猜，也不把历史检查清单当 Pipeline。需继续推进旧任务时，在明确选中的 Goal 中执行 `hoopoe-cli pipeline-bind <todo> rook-delivery@1` 绑定一次；已绑定的任务不能换模板。

Rook 模板：开发 → Review → Multica 上传评估 → 合入 → 主流量上线。阶段更新由受现有 Chief generation/Todo revision 限制的 `hoopoe-cli pipeline-set <todo> <stage> --status ... --generation ... --revision ...` 记录。键是 development/review/multica/merge/production。完成要附 `--evidence artifact:<version-id>`，证据须绑定该 Todo。后阶段不能跨过未完成阶段；主流量上线要单独回执，不复用合入回执。记录阶段不代替授权，也不触发部署。

工作台左侧任务目录及进展分别折叠；中间只显示监管对话；右边展示 Agent 与相应回执。设置显示任务绑定，不在查看时修改现有模板。

## 管理本机的 Runtime

不要把 shell alias 当成 Core 能启动的程序。先准备一个操作员审核的、可直接执行的封装，再登记。凭据由执行机器上的 Provider 原有配置管理，不写入 registry。不同操作系统各自登记各自的可执行入口，Mac 只做观察时可以没有 Runtime。

```sh
hoopoe-cli runtime-register codex codex /absolute/path/to/codex --args-json '["--no-daemon"]'
hoopoe-cli runtime-register iscc claude-code /absolute/path/to/iscc-wrapper
hoopoe-cli runtime-register mscc claude-code /absolute/path/to/mscc-wrapper
hoopoe-cli runtimes
hoopoe-cli --goal <task> runtime-pin chief <name@version>
hoopoe-cli --goal <task> runtime-pin development <name@version>
hoopoe-cli --goal <task> runtime-bindings
# 原有 launch 的 wake、generation、revision 等要求不变，加 --runtime-role development
```

版本绑定具体机器及可执行入口。更新登记产生新版本，不覆盖原版本；入口被替换或任务迁到另一台 Core 时，原绑定不能静默改用默认运行时。已绑定的 Chief 不会因此重启；现有 Task 不指定 Runtime 就沿用原启动配置。设置页能读取机器清单，任务进展区显示选择的版本。列表上的「启动入口可用」仅代表该文件仍可执行且未变化，不代表已登录或已验证原生 Agent 启动。

在「设置 → 默认执行」可为所选工作区分别预设主控、开发入口。新任务创建时把当前的入口版本及模型固定下来，不会随工作区默认值后续改变，也不会自动启动。自定义入口不允许改写模型。 Core 不替换已登记的可执行封装，不注入额外的 sandbox 或权限模式；个人工作区的原生运行方式由该工作区配置。工作区及 worktree 不是安全沙箱，也不因此获得阶段外的推送、合入或上线授权。

## 选择原生模型、Magpie 或自定义入口

在 Task 左侧选择「执行入口」；先选角色和入口。原生 Codex 读取执行机器的安全模型缓存（没有就显示原生默认），Claude Code 支持原生模型别名（是否能调用取决于账户）。Magpie 从该 Core 自己的网关读模型列表。自定义入口不显示、不接收模型字段。运行中的 Chief 保持原配置。

- 在该机器已有 Magpie（yetone 模型网关）时，在左上选择工作区（一个工作区对应一台运行 Hoopoe Core 的机器），从「设置 → 模型」配置 Magpie。填该 Core 的本机端口，先检查模型目录，再保存；失败不会覆盖原配置，Mac 也不会替远端保存。也可用 `hoopoe-cli magpie-connect --port 3425`；网关需要鉴权时，在同一 Linux/Mac 用户下提供 `--key-file /absolute/owner-only-file`，权限 0600，不上传密钥或保存到启动参数。首版只连执行 Core 的 IPv4 loopback，不使用客户端电脑的地址。
- 可直接用 `hoopoe-cli --goal <task> runtime-select development magpie:codex --model <id>`。修改已有绑定时加 `--expect <旧 ref>`；同一选择可幂等重试，其他过期写入拒绝。从 `runtime-choices` 获得实际入口和模型。
- Magpie 的独立进程 HOME 与原生配置分开。Codex 使用稳定 provider ID 和 Responses；Claude Code 使用 Anthropic Messages。不会切换用户的默认账号或改写 iscc/mscc/pro_cc。网关不可达或模型消失时锁住这次派发，不回退到原生；它也不等同于上游限额已通过。
- UI 显示请求的模型/路由组，而非宣称实际 served upstream；若没有可关联到该次运行的网关回执，不推断最终模型。跨主机网关、原生 Codex 的模型菜单不在首版范围。

## Orca Task 定义导入（首个兼容切片）

在 Orca 的协调者上下文里用 `orca orchestration task-list --run <run-id> --full --json` 导出同一个 Run 的全部任务；也可用 `task-create --full --json` 的单条回执导入没有依赖的任务。把 JSON 原样交给执行侧 Hoopoe Core：

```sh
hoopoe-cli orca-task-import orca-tasks.json --source orca-workstation --project demo --scope develop
```

`--source` 是同一 Orca 安装的稳定本地名字，不是运行时连接。保留 Task ID、原样 spec、依赖和父子关系；父子归属不等于依赖。不带入 Orca 会话、凭据、结果或完成状态。相同的来源和 Run 重试只返回原 Goal；变更后的定义不能覆盖在跑的任务。先用 `--scope observe` 可导入和查看任务定义但不授予执行权限，`develop` 才给本地 worktree、launch、send 范围；这两个范围不能在导入重试时互换。导入只建立本地 Todo 和依赖门，不自动启动 Chief 或 Worker。回执中的状态是本地 Todo 状态，并非 Orca 六态协议；原生 run/dispatch 回执映射和一键接管仍需另验。

## Background service

After activating the release, run the installed Core entry with the workspace owner's catalog, not a temporary preview or a Git checkout:

```sh
mkdir -p -m 700 "$HOME/.local/state/hoopoe/run"
"$HOME/.local/share/hoopoe-workbench/current/bin/hoopoe-core" serve \
  --host 127.0.0.1 --port 18769 --start-file "$HOME/.local/state/hoopoe/run/start.url"
```

On Mac use a user LaunchAgent (RunAtLoad + KeepAlive); on Linux use the host's
user systemd or its existing service supervisor. Keep the same catalog and peer
registry across upgrades. The start file is owner-only; do not copy the
bootstrap link into service logs. SSH peers invoke the same installed entry as
`hoopoe-core peer`; no public HTTP listener is needed for cross-host access.
The CLI can be linked into the user's PATH independently. Both entry points
support `--version` to print the exact installed Git commit.

### Development Bot behavior

On every workspace, the built-in Development Bot starts with the same
packaged Markdown behavior. Add a private `development-bot.md` (mode 0600) to
the owning Core's goal catalog to supplement it. Hoopoe snapshots the
combined text and its version for each new dispatch. Existing sessions keep
their original snapshot. The selected native Claude Code or Codex process
does the work in its own Herdr session; no instructions grant permissions or
replace the runtime. The task and its acceptance criteria are passed
separately from the Bot definition.

### Orca Bot runtime bridge (Markdown-only slice)

Use the existing Bot Host to inspect, install, and explicitly enable a
reviewed Orca Home, share, or community template. Export that exact installed
revision into an owner-only local file (create it with `umask 077`):

    agent-stack-bot STATE export BOT_ID > exported-bot.json

In a managed development dispatch, select it with
`hoopoe-cli ... launch TODO --orca-bot-export exported-bot.json ...`.
The owning Core verifies the Bot Host revision and snapshots the role, memory
and bound Markdown references separately from the execution receipt's Runtime.
The Core uses its existing development Runtime selection; source agent, model
and launch options are never used to select, configure or authorize the process.
The first task message passes the Bot definition into the actual native Herdr
session. Missing dependencies and unsupported tool/connector bindings still
block launch. Automations are not activated. Executable Skills and native Skill
asset mounts are not supported by this slice.

For the reverse direction, `hoopoe-cli orca-bot-export NEW_DIRECTORY` writes a
local Orca import folder, without a Runtime, credentials, workspace overrides,
task memory or automations. Choose the receiving Runtime in Orca. The optional
`--agent codex` or `--agent claude` supplies a target Orca metadata hint only;
it does not change the Bot's definition or version. The receiving owner still
needs to approve native registration. A folder is not evidence of an Orca run.

### Native Worker startup blockers

A confirmed Worker launch is not a native readiness or task-delivery receipt.
On the owning Core, Hoopoe checks the matching Herdr terminal and live
viewport before binding it. A recognized directory-trust or hook-review
prompt becomes a durable `worker.startup_blocked` event and a blocked task
status with the exact session and checkout. The existing launch remains
pending; the Core polls it, and associates it only after the known blocker
has cleared and the native process is ready. Transport loss and incomplete
screen reads do not clear a previously observed prompt. The controller can
finish its own turn without advancing delivery.

A Bot does not decide whether work takes place in a worktree. Pipeline and
the executing Core select the checkout and hand the Bot its scope.

For a task whose Pipeline already authorizes both a managed worktree and its
development launch, the executing Core uses that exact admitted worktree
and the pinned Claude Code entry to prepare directory trust. There is no second
workspace rule to configure. Worktree identity, ownership and local native
configuration must agree; no global provider, Hook, tool permission or native
permission mode is changed. Unrecognized paths, checkout-defined startup
settings and genuinely unresolved native prompts stay visible in the original
dispatch. Worktree trust is not a sandbox or merge/publish authorization.

Registered custom commands are invoked verbatim; do not add defaults that
remove native capabilities or change the user's permission mode. Rook's
Pipeline governs its worktree and concurrency limit even when a Bot is present.
Check the native prompt through the existing operator path if it actually
appears; do not add a management-layer approval switch.

### Direct Codex startup from Dot

For a direct `hc run`, Dot can run `hoopoe-cli codex-admission launch` inside
the terminal on the executing host. Use the Workspace's `CHIEF_TIME_CATALOG`,
the existing `CODEX_HOME`, and the canonical working directory. The owner
registers the native binary and approves the Workspace's code roots once from
a local shell outside hc.

```sh
hoopoe-cli runtime-register dot-codex codex /path/to/codex --args-json '["--no-daemon"]'
hoopoe-cli codex-admission approve --workspace-root "$code_root" --runtime "$runtime_ref"
hoopoe-cli codex-admission check --checkout "$directory" --runtime "$runtime_ref"
hc run --keep --label "herdr.space=$space" --label "herdr.tab=$tab" --cwd "$directory" \
  env CHIEF_TIME_CATALOG="$CHIEF_TIME_CATALOG" CODEX_HOME="$CODEX_HOME" \
  /path/to/hoopoe-cli codex-admission launch --runtime "$runtime_ref"
```

Use the `ref` returned by `runtime-register`. The policy covers code under the
approved roots, linked worktrees registered with those repositories, and
temporary directories under the returned `workspaceTmp`. A task can create
scratch directories there with `mktemp -d "$workspace_tmp/task.XXXXXX"`.
The owner can include an existing private scratch root with `--temp-root`.
The exact host `/tmp` is also available as a working directory and retains its
normal use for test output. Its other subdirectories need Workspace scope.

The policy is bound to this Workspace, host, Runtime version and default
Codex Profile in this `CODEX_HOME`. `revoke --runtime "$runtime_ref"` removes
the policy. Earlier checkout approvals do not grant Workspace scope.

The launcher supplies exact directory trust to the current Codex invocation.
It preserves saved Codex trust and leaves Hook trust and command approval
with Codex. `hooks_review_required` starts the TUI for native Hook review.
`project_settings_require_approval` flags project settings beyond Hook
definitions and model preferences, project command rules, or redirected
project settings. The installed Codex TUI cannot load those directories as
trusted while ignoring those settings. A saved explicit Codex denial also
blocks admission.
Workspace admission grants no MR, merge or release authority.

This entry supports the native default Profile with `--no-daemon`. The Codex
App Server does not accept the TUI's named `--profile`, so named Profiles and
launch overrides return `runtime_unsupported`. Raw `hc run codex` and native
resume commands that invoke Codex directly run outside this admission entry.

### Direct native Pipeline (opt-in)

The owner can run eligible Development and Review from the local Core without
a Herdr coordinator. This does not change the default launcher for existing jobs.
Create a Todo with the bound Pipeline and development authority (`launch`,
`send`, `worktree`), then create its managed worktree as usual. On that Workspace,
save a local operator-owned plan, for example:

```json
{
  "worktree": "/absolute/owned/worktree",
  "development": {"runtime": "codex"},
  "review": {"runtime": "claude"},
  "checks": [["python3", "-B", "-m", "unittest", "test_pricing"]]
}
```

```sh
hoopoe-cli --goal TASK native-pipeline TODO /path/to/plan.json --wait 180
```

The plan is pinned to the Todo contract on first execution. The Core records the
dispatch before calling the Runtime; repeating the same command polls the existing
turn, not a new one. The owner-side Core service continues explicitly
started plans on its configured socket if the CLI exits, and resumes them after
Core restarts. No plan is discovered or started merely by opening a Task. A
pending or uncertain turn is not verification. Core records
a clean committed candidate and runs the supplied checks itself. Verification runs
in a fresh detached checkout and separate native session, then rechecks the exact
candidate. The standard Pipeline stops at Verification. A Rook Pipeline without
a registered MR records an independent local Review for the exact candidate.
The Todo stays eligible and formal Review waits for the open main MR with the
same head and diff base.

With express authorization to publish the owned branch and open its GitLab MR,
the operator can add the following field to the plan and run the same command:

```json
"open_mr": {"host": "gitlab.example.com", "project": "team/repo", "required_checks": ["test"]}
```

Hoopoe matches the push URL of `origin` to that project, pushes the reviewed
commit without force, and opens an MR to `main`. Core recovers the original
action by reading the owned GitLab project and source branch. A known IID
awaits exact `diff_refs` without another push or creation request. After an
uncertain result, Core reads back the original action even if the MR list is
temporarily empty. The existing operator `delivery-target` command still binds
an expressly authorized existing MR.

The runner records formal Review and leaves Multica, merge and release to the
subsequent Pipeline stages and their authority. Runtime policies and credentials
remain owned by the Workspace.
