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
