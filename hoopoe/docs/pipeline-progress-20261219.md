# Hoopoe Pipeline 推进：进展与验收入口（2026-12-19）

本文是给另一台机器同步用的脱密摘要。它不含本地路径、私有 MR、凭据和原始日志。
本分支未合入、未发布、未部署。

## 范围

目标是让 Hoopoe 按既定 Pipeline 推进真实任务。Orca 是复用基线，只补阻断推进的实际缺口。

本分支在主干之上有两部分：

- Hoopoe 开发基线，共 77 个提交，包含三栏工作台、跨机 Core、原生 Runtime 和 Pipeline 模板。
- 本轮候选 `579255e9e9cf21e8c7f11588081e4d7e8099c40f`，以及其后的一条反例测试和本文。

## 本轮候选改了什么

- `delivery.reconcile` 由 SuperAgent timer 触发，不经过 Chief 的模型轮次。它读回 MR head、必过检查和 Review 回执，持久化后按授权推进阶段。
- SuperAgent 新增 control 通道。timer 可以带 `control` 字段，宿主用确定性回调处理，不占用 Run。
- CI 观察按候选 SHA 逐个必过检查记录。换 SHA 后旧 SHA 的检查不计入新候选。
- Review 投影的 `current` 要求未作废，且 head、base、目标分支与当前观察一致。
- Web API 的 Pipeline 投影带 `observed`，含候选、CI 状态、检查和阻塞原因。

## 状态分三类

会话显示 done 不等于目标完成。下面只把在真实运行的 Core 上读到回执的项列为 A。

### A 已实现且真实验收（在已安装的旧 release 上）

| 领域 | 内容 |
|---|---|
| Bot 到 Worker | Core 按 Task 的 development 绑定启动 Worker 并装载开发 Bot。首次任务送达，原生 transcript 确认接单 |
| Orca 复用 | Reviewer 是按需派发的普通 Worker，在一个真实 MR 上走通一次。前置是操作员手动补了 Todo 授权 |
| 任务推进 | Core 读回一个真实 MR 的 head 和开发回执并持久化。同一事实再读两次没有重复写 |
| HC 消息 | 消息入队没有被记成原生接收。结果不明期间 Core 拒绝对同一 Todo 再启动 Worker |
| Runtime 配置 | Task 的 development Runtime 可从自定义 Claude Code 入口换成原生 Codex |

### B 已实现但仅模拟或未回测（本轮候选）

| 领域 | 内容 | 证据类型 |
|---|---|---|
| 任务推进 | 外部状态变化由 timer 自查并推进阶段 | 临时 goal 加模拟 forge |
| 任务推进 | 漏一次通知并重启进程后只推进一次 | 两个独立进程共用一个临时 goal |
| 任务推进 | 同一 MR head 和 CI 重复回读不重复推进、不重复派发 | 单元测试加模拟 Reviewer 回执 |
| 任务推进 | 旧 SHA 的绿 CI 和已作废 Review 不推进新候选 | 单元测试 |
| 任务推进 | 旧候选有未决 Ask 时仍能发现新 SHA | 单元测试（本分支新增） |
| Core 与 UI 同步 | 只读 API 投影与 Core 的阶段、候选、同 SHA 的 CI、Review 一致 | 比较 API 返回，页面未实看 |

### C 未做或阻塞

| 领域 | 内容 |
|---|---|
| HC 消息恢复 | Hoopoe 发送仍直接调 `hc send --json`，不带 request ID。主干 `herdr-tools` 已有 `send --request-id --recoverable`、`send-wait`、`send-receipt`，尚未接入。真实断连、Core 重启、transcript 对账没有跑 |
| 任务推进 | 失败返回原 Worker 只发一次；统一验收入口；换另一个 Task 复验 |
| 任务推进 | 自动阶段转换与按需派 Reviewer 不需要人补授权；Review 阶段的 typed receipt 写入被 Core 拒绝 |
| 执行身份 | Worker 记录没有机器和实际 Runtime ref；`--argv-json` 与 Task 绑定不一致时 Core 不拦；启动配置继承的三条回归 |
| HC 监管 | HC 没有 Task 和 Dispatch 标签；Worker 没有自带 Herdr 标签；忙时发送被记成 absent |
| 运行保障 | 模型推理限流与原生审批服务限流不区分；同类中断第二次仍需操作员介入 |
| UI | 交办的配置、Bot、Pipeline、三栏、Verify、监管中断显示、集中待处理入口，没有一条在页面上实看过 |

## 已跑的检查

在本分支 HEAD 上重跑。命令从仓库根目录执行。

```sh
cd hoopoe/tests
PYTHONPATH=../src python -m unittest test_superagent_bridge test_delivery_reconcile
```

结果见提交说明。候选的全量回归由开发 Worker 报告为 Python 445 项、18 跳过、0 失败，SuperAgent 91 通过、1 跳过。操作员没有复跑全量。

## 另一台机器的验收入口

前置：Node >=22.20 <23，Python >=3.10。详见 `hoopoe/docs/standalone-workbench.md`。

```sh
git fetch origin progress/hoopoe-pipeline-reconcile
git checkout --detach FETCH_HEAD
scripts/build-hoopoe-workbench.sh <输出目录>
python3 scripts/install-hoopoe-workbench.py install <输出目录>/hoopoe-workbench-<sha>.tar.gz --sha256 <sha256>
python3 scripts/install-hoopoe-workbench.py activate <完整 Git SHA>
```

安装是并排安装，`activate` 才切换。回滚用 `activate` 指回上一个 SHA。是否在某台机器上 `activate` 由该机器的操作员决定，本文不授权。

建议按下面顺序验收，每项记录版本、操作和读到的回执：

1. `hoopoe-cli --version` 和 `hoopoe-core` 可执行，`hoopoe-cli serve` 能打开工作台。
2. 页面实看：三栏布局；设置里的工作区、执行入口、模型；Task 的 Pipeline 阶段与 Verify 区是否显示候选、CI、Review、阻塞原因。
3. 建一个隔离 Task，登记一个可控 MR，观察 timer 是否在没有任何人工消息时把阶段和 `observed` 写进 Core，再由页面读回。
4. 重启 Core 后重复第 3 步，确认没有重复推进和重复派发。
5. 推一个新提交到同一 MR，确认旧 SHA 的 CI 和 Review 不再显示为当前。
6. 对照 C 表，确认页面没有把未实现的项显示成已完成。
