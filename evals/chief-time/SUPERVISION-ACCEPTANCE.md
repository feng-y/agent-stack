# Hoopoe 监管验收约束

**等待归工作流引擎，判断归 Agent。** Core 和通用 SuperAgent 负责持久化等待与事件推进；HC 只观察和传递原生会话事实，不另建一套任务状态。Hoopoe 保存本项目的验收、授权和推进策略。

## 设计约束

- 收件箱里有同一 Task、阶段和派发的真实回执，优先处理它；若和兜底计时器同批到达，读回执后再决定兜底是否还有效。已被对应回执或下一次已接手派发替代的兜底应退场。不能把计时器到期、Worker 在线、终端结束或 Core 已收单，当作该阶段验收通过。
- 兜底计时器只负责触发核对，不授予执行权限。 专门等待候选时，用 `timer ID TODO SECONDS REASON --await-dispatch DISPATCH_ID --generation GEN`，传当前已接手的派发 ID（首轮是启动派发 ID；显式 `send --repair-of` 修订使用该 send action ID），不可用终端地址或普通 send action。能从已有事实判断的就由 Core 判断。确需决策时才唤醒 Agent；只有等待时，应写明下一次检查并结算当前唤醒，不在一个唤醒中 sleep、轮询或等 Worker。普通提醒和审批期限不能被无关回执取消。
- 保留串行写入和原派发标识。没有可核实的 Worker 状态时走原兜底；确认还在工作才可有界地延后。不能因为超时就强行结束会话、跳过验收或重发结果未知的动作。
- 展示「回执已入账、等待处理」与「阶段验收」的区别。积压不是任务完成，也不等于 Worker 没接手。用真实事件和结算时间记录延迟，不用主控在线时间代替。

## 回归与验收

| 场景 | 必须能断言 |
| --- | --- |
| 兜底先触发，候选 34 秒后到 | 正在执行的旧轮次不被打断；新回执当即可查，不虚报完成；旧轮次结算后，候选进入下一轮，不再等下一次兜底，不重复派发。 |
| 回执与兜底同批到达 | 同一 Task 的回执排在兜底之前；已完成的派发不会被计时器重启。 |
| 派发仍在工作、失联或没有确定回执 | 确认正在工作的派发只有限次延后；未确认时仍唤醒核对，不用在线或旧心跳伪造接手。 |
| 错阶段、错任务或旧候选 | 不更新当前验收状态，不取消无关的计时器或审批期限。 |

提交前至少运行 `PYTHONPATH=hoopoe/src python3 -m unittest discover -s hoopoe/tests -p test_state.py`。改到持久化或重连路径时，再核对同一回执在重启后仍可查且只有一次有效推进；不要求所有普通改动都跑真模型。上线验收用一个真实 Task 分别记录计时器应触发/实际触发、回执入账、接手处理和阶段结算的时间。报告「入账到接手处理」耗时，不以计时器准时或最终转绿代替。

参考：[Temporal 消息与等待](https://docs.temporal.io/develop/python/workflows/message-passing)；[Azure Durable Functions：外部事件与计时器竞争](https://learn.microsoft.com/en-us/azure/azure-functions/durable/durable-functions-human-interaction)；[AWS Step Functions：回调与心跳](https://docs.aws.amazon.com/step-functions/latest/dg/connect-to-resource.html)。

### Same-session revision after a candidate report

Orca preserves a new Dispatch with explicit `retryOf` (worker-start RPC) and does not replace
the predecessor. Hoopoe uses existing confirmed Chief send actions for an explicit repair on an
already-bound native session: no new launch, no new ledger. Regress same Task and Worker
reporting SHA A, then a repair to SHA B: an unmarked send, an unconfirmed repair, or SHA A on
the repair must not certify SHA B. Once the exact input and SHA B arrive, only B is eligible
for Development acceptance; SHA A's report and evidence remain intact.

### A Task note on an HC-backed Task

A note in a bound HC-backed Task is not considered handled just because the Task
stored it. Keep one user-facing receipt; distinguish a durable note awaiting the
Chief wake, the exact claimed wake, and a settled supervision round. None of
these is a Worker completion or permission to open a merge request. Repeating
the same message ID and recovering transport must not create a second wake
carrier. Pausing leaves the note queued. An existing native Pipeline must keep
its own feedback path, and do not replay historical no-route notes on upgrade.
