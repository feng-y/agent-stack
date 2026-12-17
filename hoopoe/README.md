# Hoopoe

Hoopoe 是本地研发 Goal 管理 Agent。每个独立 Goal 有自己的原生 Chief
Session 和持久 Profile。CLI 和 Herdr 读取同一份状态。Rook Kanban 可按 Goal
显式链接，已链接 Task 的 Spec 和状态继续由 Rook 管理。

## 安装：Python Package + 原生 Skill

`hoopoe-cli` 是正式命令。`chief-time` 已废弃，只保留为旧部署的兼容入口；
请把新指令和新脚本切到 `hoopoe-cli`。Wheel 文件名、已有 Profile、状态路径及
Chief Skill 标识在此迁移中不变。已通过实测评估的旧 Chief Skill 与操作手册也保留原样，
其 `chief-time` 指令继续通过兼容入口执行；新 Bot Skill 使用 `hoopoe-cli`。

Python 3.10+、hc、用户已经配置的 Agent Provider 是运行前提。
使用标准 Python 包安装方式（推荐 pipx 或独立 venv）：

```sh
# 已取得 wheel 时，离线安装，无运行时第三方 Python 依赖
pipx install ./chief_time-0.1.0rc8-py3-none-any.whl
# 或者在已激活的 venv 内：
python -m pip install ./chief_time-0.1.0rc8-py3-none-any.whl
hoopoe-cli --version
hoopoe-cli doctor
```

原生 Skill 由已安装的 Python Package 直接分发，无需 Node.js：

```sh
hoopoe-cli install-skill
```

默认安装到 Codex 的 `~/.agents/skills/chief-time` 和 Claude Code
的 `~/.claude/skills/chief-time`（支持 CLAUDE_CONFIG_DIR）。重复安装更新
由本包管理且未被本地修改的 Skill 文件；同内容的既有 Skill 可直接接管。
本地修改默认不覆盖；`--replace` 仅用于明确替换 Chief Time 的资源文件。
pip 本身只安装包资源，不隐式更改 Agent 用户目录。
Hoopoe 的 Skill 只随应用分发，不从通用 Skill 仓安装。
Skill 仅定义角色和操作契约；所有执行、状态读写均调用已安装的
`hoopoe-cli`。不要从 Skill 目录运行另一份 Python 代码。
Wheel 及 sdist 由本目录的标准 pyproject 构建：
`python -m pip wheel --no-deps .`。
不依赖自定义 tar 安装器、开发 worktree 或 PyPI 已发布的假设。

## 交办、查询与恢复

准备一个专用于该 Goal 的原生 Chief hc 终端。保留 Runtime 的原生 Session。
以下命令在用户 shell 执行。每个独立 Goal 换一个名字和 Chief 终端。
`HERDR_SPACE` 和 `HERDR_TAB` 使用本机 Herdr 的实际 ID。

```sh
hc run --bg --keep --name chief-package-fix \
  --label "herdr.space=$HERDR_SPACE" --label "herdr.tab=$HERDR_TAB" \
  -- pi --session /private/package-fix-chief.jsonl

hoopoe-cli --goal package-fix discover --project /path/to/checkout
hoopoe-cli --goal package-fix add work '修复包安装失败' \
  --acceptance '原始安装命令通过，保存对应提交和命令输出' --auto --allow send
hoopoe-cli --goal package-fix bind work <明确移交的-worker-hc-address>
hoopoe-cli --goal package-fix start --terminal <chief-hc-address>
hoopoe-cli --goal package-fix chat
hoopoe-cli goals
hoopoe-cli --goal package-fix inspect work
```

把一个已存在的 Todo 连同原 Worker 移交给另一个 Thread：

```sh
hoopoe-cli --goal old-thread transfer-todo work --to new-thread \
  --revision 7 --request move-work-20261212 \
  --authorization '用户指定 new-thread 接管'
```

源 Thread 先被 fence，Worker 标签随后切到目标 Profile；目标提交 Todo、已确认
Action、原生回报、方案、Artifact 引用后，源 Thread 不再派发。重复 `--request`
读取同一条移交记录，不重复复制；源 Thread 的原始记录仍可查询。

已知当前目标、报告和证据可从 `inspect`、`history`、`group` 读回。需要用户
决定时，Chief 开一条带影响和建议的 `ask`，由用户执行 `answer`，其余进展
从事件继续。用户可随时把 Todo 切到 manual 或 paused。

要托管到正常退出，交办时再加 `--allow retire`，绑定时再加
`--pi-ref /private/pinned-worker.ref`。该 Worker 需要通过
`pi --session /private/worker.jsonl --extension "$(hoopoe-cli pi-extension-path)"`
运行，并在其环境中设置
`CHIEF_PI_SESSION_REF=/private/pinned-worker.ref`。可以用原 Pi Session 文件和
工作目录继续已经开始的工作。真实研发终端沿用 hc 的 keep 和 Herdr 归属。
交接前先确认无人继续操作该 Worker。普通绑定适合只读监督或明确授权的推进。
只有指定原生回复经过实际验证和验收，Chief 才能发正常退出并读回归档。

关闭 Chat 或 Herdr 面板不停止管理。若需更换 Chief 终端，先执行
`hoopoe-cli --goal package-fix stop`，在新 hc 终端打开原 Runtime Session，
再 `start --terminal ADDRESS --replace`。Goal、进展、证据、待处理事件均留在
原 Profile。保留不确定动作并先核对回执。停止 Chief 不关闭 Worker。

## Herdr 桌面

在桌面机器安装同一 wheel 后：

```sh
# 本机，固定到一个 Goal
hoopoe-cli --goal package-fix install-herdr
# 远程 Chief host（使用目标机器实际 CLI 路径）
hoopoe-cli install-herdr --machine <hc-machine-alias> \
  --remote-cli /absolute/path/to/hoopoe-cli
```

更新已有本产品 Mod 时追加 `--update`。默认 Profile 由远程 CLI
自己的 CHIEF_HOME / XDG_STATE_HOME 决定，必要时指定
`--profile-root`。Herdr 命令面板搜索 Chief Time，使用原生窗口。
Mod 直接调用 pip 安装的 console entry point，使用其解释器，不调用
桌面的 python3 去加载远程包。

## 从 ChatGPT 交办到 Thread

ChatGPT 或其他外部会话通过 `hoopoe-cli handoff` 交办。同一个
`source.system` + `source.conversation` 始终映射到同一个 Thread。首次交办创建
Thread、启动它的 Chief 并投递交办消息。后续交办追加到同一 Thread。

```sh
hoopoe-cli handoff request.json
hoopoe-cli thread-status <thread> --request <requestId>
```

`request.json` 的字段：

- `requestId`：交办的幂等键。同一 `requestId` 重复交办返回同一条消息。内容不同则报冲突。
- `source`：`{system, conversation, turn?, url?}`。
- `project`、`title`、`summary`：必填。
- `authorization`：用户实际给出的授权。缺省时 Chief 只讨论，不实施。
- `openQuestions`、`progress`、`remaining`：可选。
- `artifacts`：`[{path|url, title?}]`。`path` 必须是本机已有文件，交办时记录 sha256。
  URL 不得带 token、key、secret 或 auth 参数。同一文件版本（canonical path + sha256，
  URL 为地址 + version）只记录一次，并累计引用它的 `requestId`。文件内容变化后
  再次引用，记录为新版本。
- `workers`：`[{address, scope}]`，仅供 Chief 参考，不授权接管。
- `delegate`：`{id?, goal, acceptance, allow}`，创建一次带授权的 Todo。

输出包含：

- `thread` 和 `link`：Web 入口 + `/?thread=…`，不含启动凭据。Web 入口依次取
  `CHIEF_TIME_WEB_URL`、`hoopoe-cli serve` 写入 catalog 的 `.web.json`。两者都没有时
  `link` 为 `null`，`web` 为 `not_configured`，`note` 说明如何配置。
- `web`：链接可达状态，为 `open`、`login_required`、`unavailable`、`unreachable`
  或 `not_configured`。
- `chief.state`：为 `started`、`running`、`waiting_for_native_readiness` 或 `blocked`，附原因。
  等待原生就绪时，`chief.prompt` 标出终端停在的已知对话框：`hooks_review`、`update`
  或 `directory_trust`。
- `chief.herdr`：Chief 终端的 keep 和 Herdr 标签结果。
- `message.state`：为 `queued`、`delivered`、`processed` 或 `replied`。

Chief 未就绪时交办消息仍持久入队并出现在 Thread，只是不会送达；`chief.state`
单独说明启动阻塞，`thread.json` 的 `startIntent` 保留未完成的启动。Driver 仍会
观测已绑定 Worker，并按 15s、120s、900s 的复查窗口读取同一个 hc 终端；Chief
就绪后同一条消息进入首个 wake，不会因一次启动失败而丢失，也不会因重复交办而
重复登记。显式 `stop` 清除该意图，Driver 不会重新打开。Chief Time 不代替用户
回答原生对话框，hooks 信任由用户在终端里决定。

交办和 Web 用同一套 Chief 启动：Chief 终端执行 `hc keep`，并打上
`herdr.space`/`herdr.tab` 标签，默认都是 `chief-<thread>`。`--herdr-space/--herdr-tab`
可以改成本机 Herdr 的实际 ID，改后写入该 Thread 的 `thread.json`，Web 启动也沿用。
每次启动都重新应用，可以给漏标的 Chief 补上。

可选环境变量：

- `CHIEF_TIME_CATALOG`：换用独立 catalog，例如隔离测试。
- `CHIEF_TIME_CHIEF_ARGV`：Chief 的启动命令，JSON 数组。默认是
  `["codex", "-c", "check_for_update_on_startup=false"]`，更新提示不阻塞 Chief 启动。
- `CHIEF_TIME_WEB_URL`：Thread 链接的 Web 入口，覆盖 `.web.json`。

## 本机 Web

`hoopoe-cli serve` 在浏览器打开本机 Thread 工作台。一个 Thread 就是 catalog
里的一个 Goal Profile。左侧按项目列出 Thread，徽标是有待决事项的 Agent 数。
中间是与 Chief 的对话，Chief 的待决事项以卡片出现在对话中，答复写回同一对话
并显示 Chief 的回执。右侧 Agents 面板列出待处理和活跃的 Agent 及其时间轴。
「进度时间轴」按依赖列出 Todo，「关键产出」列出关联的文件和链接。

项目旁的 ＋ 新建空白 Thread，第一条消息创建它并启动 Chief。标题和关联上下文
可选，没有必填的目标或验收字段。Chief 无法启动时，页面显示实际原因，
草稿保留在输入框中。Chief 终端停在原生对话框（例如 codex 的 Hooks need review）时，
提示条给出终端地址和 Herdr 位置。用户在终端处理后点「重新检查」，草稿随即发送。

在用户 shell 中启动。保留现有 Chief 使用的 `XDG_STATE_HOME`。

```sh
hoopoe-cli serve --port 8768
```

打开打印的启动 URL。页面会用 URL fragment 换取 HttpOnly Cookie，
并从地址栏清除 fragment。启动 URL 拥有该用户对这个 Goal 目录的
浏览器访问权限。请当作本地凭据保管。按 Ctrl+C 停止 Web。
Chief 和 Driver 可以继续接收 CLI、Worker 和定时事件。重启 Web 后
用新启动 URL 重新打开原 Goal。

已启动的 Chief 可通过现有 `settle` 将回执显示在时间线中。若要同时记录
Pi 的原生助手回复，给新的专用 Pi Chief 使用现有 Session 扩展与私有
引用文件。先在该 Session 完成一轮普通交互，让 Pi 建立 Session 文件，
再绑定 Chief。

```sh
CHIEF_PI_SESSION_REF=/private/chief.ref \
  pi --session /private/chief.jsonl --extension "$(hoopoe-cli pi-extension-path)"
# 上面的 Pi 命令在专用 hc 终端中运行。下面在用户 shell 中运行。
hoopoe-cli --goal package-fix start --terminal <chief-hc-address> --pi-ref /private/chief.ref
```

Web 监听 `127.0.0.1`。返回的 `link` 里的 `127.0.0.1` 是服务所在机器的 loopback，
不等于 Mac 已能打开。已有授权 SSH 路径可以从 Mac 转发到同一
lemon_32t 进程所在的主机或容器。先通过已有 SSH 别名核对远端身份和
Web 页面，再建立转发。Mac 端口与服务端口相同，返回的 Thread 链接就能原样打开。

```sh
ssh <existing-authorized-alias> 'hostname -s; curl -fsS -o /dev/null http://127.0.0.1:8768/'
ssh -o ExitOnForwardFailure=yes -N \
  -L 127.0.0.1:8768:127.0.0.1:8768 <existing-authorized-alias>
```

Mac 端口被占用时换一个端口，并把启动 URL 和 Thread 链接的端口改成同一个值。
启动 URL 只经同一受控连接私下读取，例如 `ssh <alias> cat <serve 输出文件>`，
不粘贴到聊天或报告。在 Mac 浏览器先打开启动 URL 登录一次，再打开 Thread 链接。
核对 Goal 列表、切换和刷新。会触发执行的操作使用明确为验收移交的
Goal。RDC/RDR 的命令可达性尚未证明存在浏览器转发路径。

在已有 Chief 运行时，可以另建 venv 安装 Web wheel，仅从该 venv
运行 `serve`。这样可以继续使用原安装的 Driver 和 CLI。当前 Web
要求 Profile schema 与安装包一致。对已导出的 Profile，Web 可以
读取历史，Store 拒绝写入。

构建 Web wheel 需要 Node 22.18+。安装 wheel 后只需要 Python。

```sh
npm --prefix web ci
npm --prefix web run build
python -m pip wheel --no-deps .
```

重复构建时使用干净的 Python build 目录。真实验收说明见
[本机 Web 验收](../../evals/chief-time/LOCAL-WEB-ACCEPTANCE.md)。

## Profile 迁移 / 升级

停止源 Profile 并确认 Driver 退出后：

```sh
hoopoe-cli stop
hoopoe-cli profile-export /private/chief-profile.zip

# 目标机：先安装同版或兼容新版 Python package 和 Skill
hoopoe-cli --root /new/private/profile profile-import /private/chief-profile.zip
hoopoe-cli --root /new/private/profile doctor
hoopoe-cli --root /new/private/profile start --profile native
```

目标目录必须不存在。源端导出后封存；目标端导入为 stopped，
保留逻辑身份、目标、记忆、授权、原生消息和动作回执。
原物理会话先 detached；同一原始 hc Core 可自动核对关联，
否则用 `attach <member-id> <address>` 显式确认实际 Worker。
已发送或不确定动作不盲目重发。仓库、原生 Runtime 文件、Provider 登录
需要在目标环境独立准备。私有 Profile 不提交 Git、不公开发布。

包升级由 pip/pipx 负责。先停止所有使用该环境的 Profile 和 Driver，
再安装新版本；SQLite schema 与迁移协议独立于代码路径。升级后重新执行
`hoopoe-cli install-skill` 安装匹配 wheel 的 Skill，更新 Herdr Mod。不要在旧 Driver
运行期间升级 Python 包。旧 tar 发行保留为历史证据，不作为主安装入口。

schema 9（rc7）升到 10（rc8）时，新包在该 Profile 的 Driver 持有 `driver.lock`
期间拒绝迁移，旧包拒绝打开 schema 10。新旧版本各装一个 venv，按 Profile 逐个切换：

```sh
hc kill <chief-loop-…>                       # 只停该 Profile 的 Driver 终端，Chief 终端保留
/new/venv/bin/hoopoe-cli --goal NAME status   # 迁移到 schema 10，历史 Ask 转入 decisions
/new/venv/bin/hoopoe-cli --goal NAME start-driver
```

Chief 终端、原生会话、已发送动作和未结束的 Worker 不变；新 Driver 从数据库继续，
不重发已发送的请求。旧包不读 schema 10，所以迁移前先用 SQLite backup 保存
`chief.db`；回退时停新 Driver，恢复该备份，再用旧包 `start-driver`。

`service-spec --platform linux|macos --out PATH` 生成可选 Driver
监督配置，使用安装环境的解释器 `python -m chief_time`。
Driver 每完成一次事实对账写入 `driver.heartbeat`；`doctor` 的 `driver` 项按
最近一次成功对账判断是否仍在观测，而不是只看 PID 或锁。系统服务与 native hc
的无人值守恢复须在目标机器实际验证；生成配置不启用服务。

- [Chief Skill](SKILL.md)
- [操作契约](references/operations.md)


## 验证

`python3 -m unittest discover -s hoopoe/tests -v` 运行专项回归。
真实行为复跑见仓库的 `evals/chief-time/prompt-eval/local_goal_real.py`。
它要求独立空 hc core、已配置 Provider 的 Pi 和从候选构建的 wheel。
旧 Todos prompt 与 Rook 绑定 eval 保留在原历史记录下。

## P0 管理能力

- `post @chief`、`respond`、`mail --request`：本机 Worker 主动求助与关联回复；同一回执只能经主动领取或 hc 投递之一确认。
- `survey-watch`、`adopt`：持续观察目录变化，按明确授权的 survey_id 批量接管；观察本身不授予控制权。
- `worktree-create`、`worktree-cleanup`、`recover-plan`、`recover-worker`：归属明确的 Git 工作区与逻辑 Worker 恢复。
- `coordinate`：将实际 Worker 消息关联至另一已授权目标。
- `delivery-target`、`review-open`、`review-status --refresh`、`delivery-merge`、`delivery-reconcile`：GitLab MR 或 GitHub PR（host 为 `github.com`）的独立评审、版本校验与授权合入。需要已有 glab 或 gh 认证、明确 MR/PR 与必要 CI 检查（GitHub 为 check run 名或 status context，且 PR 非 draft、mergeable_state 为 clean/has_hooks/unstable）；不自动推断合入授权。

详细命令、权限与恢复边界见 [操作契约](references/operations.md)。
本地正常退出验收目标为 Pi。Herdr 桌面、其他 Runtime 的正常退出、跨主机和整机重启分别验收。

## Herdr Tools 共享发布

当前 Web/CLI 宿主仍为兼容实现；目标 TypeScript Core 的 Herdr 读取模块位于 [`core/`](core/README.md)，直接 import 共享包。RDR 和 Hoopoe 使用[同一发布包](../../scripts/README.md)，旧 Python 宿主通过 `CHIEF_HERDR_TOOLS` 调用其中的 CLI。没有独立的 Herdr 服务，也不在 Web 前端读取本机日志。

### Bot 对话：从 Codex / Claude Code 使用 Hoopoe

`hoopoe-cli` 是主入口；旧 `chief-time` 仅用于兼容。
Chief Profile 和既有 Skill 均保持不变。Bot 对话不要求配置 Rook、Herdr 或
一个已启动的 Goal。已有 Rook / Hoopoe 工作仍使用原入口。

安装联合发布里的 Bot + SuperAgent 制品，并把对应前缀的
`node_modules/.bin` 加到 PATH（或设置 `HOOPOE_BOT_CLI` 为该前缀内
`agent-stack-bot` 的绝对路径）。随后运行：

    hoopoe-cli bot doctor
    hoopoe-cli install-skill --bot

在普通 Codex 中用 `$hoopoe-bot`，在普通 Claude Code 中用
`/hoopoe-bot`。可以要求它预览一个 Orca 分享链接，或找已安装的 Bot 对话；
Skill 会先读 `hoopoe-cli bot guide`，只使用所安装版本支持的命令。
安装分享包后默认暂停。Skill 安装不会启动 Bot 或安装其他程序。
Bot 的执行 runtime 由它的配置决定，不由调用它的 TUI 决定。

Bot Registry 位于本机 Hoopoe 用户状态目录的 `bots/`，不是当前
Goal 的状态库。这里只接 Bot 对话，暂不将 Bot 回复当作 Todo 验收，
也不派发 Rook 或 Hoopoe 外部工作。旧版直接通过底层 CLI 安装的记录，
需要在其原有状态目录重新确认后才纳入对应目录的 Bot 列表。

## Worker inbox receipts (SuperAgent profiles)

Do not use a terminal's `idle`, `done` or `blocked` observation as a
delivery, processing or task acceptance receipt. The native observer checks
the bound worker and a structured Herdr Card before emitting a typed
`worker.native_waiting` event. A repeated observation of the same native
binding and request yields the original receipt. The event can ask for input
or permission; it cannot authorize an action. Worker posts and native replies
continue to use the existing message records and FIFO inbox.

    hoopoe-cli --goal <goal> worker-inbox observe <todo> <worker>
    hoopoe-cli --goal <goal> worker-inbox receipt <inbox-id>

The host also checks structured Cards on blocked workers as part of its
existing observation pass. The inbox transaction precedes the `received`
receipt. The host commits the same event ID in SuperAgent before reporting
`submitted`. It reads the actual EventLog to project `processing`,
`waiting`, `processed` or `failed`; retries of a poll never submit another
logical event. Closing a Todo before admission yields `not_dispatched`,
not success. The message timeline exposes the receipt without copying native
command text into the message. A processed event can still have a pending
Effect; independent acceptance evidence remains required to finish the Todo.

### Source-side Agent status delivery

An operator can configure an observation sender on the terminal-owning host:

    herdr-tools push-status <terminal> --sink /absolute/path/to/status-receiver
    herdr-tools watch-status <terminal> --sink /absolute/path/to/status-receiver --interval-ms=2000

The explicit receiver executable reads one JSON envelope on stdin. For
Hoopoe the executable may simply forward stdin to its bound Goal/Todo:

    exec hoopoe-cli --goal <goal> worker-inbox ingest-status <todo>

These commands require an existing bound Worker; they do not install,
start or approve one. The producer makes an observation of a verified
native binding and status epoch and stages it before calling the receiver.
It accepts only a durable receipt that echoes the source event ID. After
an ambiguous response, the next push/watch sends the same staged event
before taking a new sample. Status is latest-observation sampling, not
guaranteed capture of all intermediate native transitions.

The receiver checks the Worker assignment, native binding and epoch.
Stale, idle, working and done reports are recorded as observations, not
permission or completion. Current blocked/error reports can wake the
Todo to check what actually happened. An exact native Ask/Approve still
needs its Card and the normal authorized decision flow. No network
listener or published deployment is installed by this example.

### Runtime 审批：单 Agent 与 Pipeline

- **单独 Agent**沿用执行机器配置的 Runtime；自定义入口原样执行，不叠加权限模式。原生审批仍由当前会话处理，不会获得 Pipeline 的审批委托。
- **Pipeline**只对已确认派发的 Worker 开放委托。执行机器默认 `human`；工作区操作员可在 Web 的「设置 → 默认执行 → Pipeline 审批」切换，也可在 owning Core 上用 `hoopoe-cli pipeline-approval-policy coordinator` 显式开启，`human` 撤回，`show` 查看。这个设置不是任务导入字段，不会被另一台 Core 的设置覆盖。
- 在当前已领取的 wake 内，主控用 `dispatch-permission-show --dispatch <派发ID> --generation <代次> --wake <唤醒ID>` 读取具体审批，再调用 `dispatch-permission-decide`，附同样的派发、代次与唤醒，加 `--request <请求ID> --decision allow_once|deny --reason <原因>`。默认模式下主控只可有理由地拒绝；批准须由操作者处理。共用现有一次性审批回执，结果不明不重发。
- 主控自身的原生审批不是 Worker 派发授权。若它被阻塞，Core 保留任务和消息并标明原因。审批委托不会改变 Pipeline 的合入、发布等业务门禁；worktree 也不是 OS sandbox。

### 接管 Rook Review

原主控因 Runtime 阻塞时，操作员可以接管原 Todo，不需要重开任务。将 Todo 保留在人工模式并登记原候选的开发回执与 MR，随后运行：

```sh
hoopoe-cli --goal <task> pipeline-enter-review <todo> --receipt <development-receipt> --revision <current-revision>
```

Core 重新核对同一 Todo 的开发回执、干净 worktree、已绑定且仍打开的 MR（head/base 都一致），一次写入「开发完成、Review 进行中」。重复提交不会重复推进。这个动作不批准 Review，不触发 Multica、合入或发布，也不给原主控扩大权限。

Review 退回时，先保存带候选标识的 Review 证据，再用 `hoopoe-cli --goal <task> pipeline-return-development <todo> --candidate <rejected-sha> --review-artifact <version-id> --revision <current-revision>`。Core 保留旧开发回执和退回记录，当前阶段回到开发。该命令只适用于尚未开始 Multica 的原任务，不撤销、更改已执行的外部操作。

### Rook Pipeline：审批后接续 Review

- 原生 Worker 审批只有拿到同一绑定、同一请求的原生 `ran` 或 `rejected` 回执才进入任务收件箱，重启后可以只读补记。一次对应一个事件，不重发按键；只有 HC 传输返回、弹窗消失或 Worker idle 不算确认。审批回执也不等于命令成功或任务验收。
- 已领取当前任务 wake 的主控，可以固定同一 Todo 的本地开发检查产物，再用 `pipeline-receipt work development <json> --generation <g> --wake <w>` 和 `pipeline-enter-review work --receipt <ref> --revision <rev> --generation <g> --wake <w>`。Core 核对主控身份、wake、干净的自有 worktree、证据版本以及 MR 的 HEAD / base。再用 `review-open` 绑定独立 reviewer 并通过现有派发账本发出审核请求。
- 独立 reviewer 和 MR 需要已绑定；这不新增主控自身的审批授权，也不授权 Multica 部署、合入或主流量发布。人工接管和驳回仍用既有操作员入口。

### 显示外部执行进度

对已绑定 Rook Pipeline 的任务，用 `review-status <id> --refresh` 读取 MR；只有目标 main、候选/base SHA、合入 SHA 齐全的合入读回才显示实际「已合入」。对于手动推进的 Multica 或主流量，先固定实际评估或发布报告，再由本地操作员执行 `pipeline-observe-release <id> <multica|production> <json>`。输入包含 `status`、`candidate`、`run`（实际构建、发布或评估编号）、`artifact`（同任务已固定证据版本）；主流量还须提供与 MR 合入读回一致的 `mergeCommit`。Web 单独显示实际进度和正式门禁。观察记录不能批准 Review，也不能作为合入/发布权限或阶段回执。

### Rook 发布执行回执

每个 Workspace 的 Core 保存自己的任务状态。发布执行器在创建发布单后、状态变化时以及上线验收时，调用本机 `hoopoe-cli --goal <goal> pipeline-caster-readback <todo> production <deployment-id>`（Multica 用 `multica`）。该命令只读 GitLab、Caster 和实例状态，不创建或重新审批发布。它校验任务绑定的 MR、目标应用和精确 SHA；只有发布单完成、所有目标实例都是该版本且健康，才记录已上线。事件和页面读模型在一个 SQLite 事务提交；重复回执不重复写历史，不补造独立评审回执。回传失败，保留原发布单 ID，使用原 ID 继续，不重发发布。
