# Chief Time × Rook：隔离真实 API 验收与交接

本文件记录 B 阶段（B2 task port、B3 Spec 契约、B4 事件消费）的隔离验收方法和实测结果。
隔离环境不是生产 Multica。生产 DNS 和 SSO 的状态单列在最后一节，不阻塞隔离验收。

## 隔离环境

- 服务端代码来自 Rook checkout `/code/b/rook-chief-kanban-20261209`，提交 `352d5993a0413e0f4818c310dace760ce2472851`。启动文件是 `skills/chief-time/tests/rook_real_api.mts`，它运行 Rook 自己的 `createRookServer`、`Kanban`、`KanbanViews`、`CompanySso` 和 `UserAdmission`。
- 数据库是一次性的 MySQL 8.0.46，库名只能以 `rook_test_` 开头。一个库同一时刻只能有一个进程持有：Rook fixture 会对库名加 `GET_LOCK`。
- SSO 走 fixture verifier：session 等于 username 即通过，名单外的 session 返回 401。这里不读取、不生成任何真实凭据。
- 客户端是真实的 `rook-chat.mjs`。Node preload 只把 `https://multica.bilibili.co` 改写到 loopback 服务。`CHIEF_ROOK_FAULT=dns|lose-before:METHOD|lose-after:METHOD` 用于注入故障。
- 协作开关已打开（`kanban.setCollaboration('1')`）。`agentTasks` 没有启用，所以超过 2000 字的 message 依赖的路径在这里测不到。

## 启动、查看、停止

```sh
cd skills/chief-time/tests
python3 rook_isolated.py start --checkout /code/b/rook-chief-kanban-20261209 --user chiefiso --user workeriso --user otheriso
python3 rook_isolated.py status            # base、/healthz、进程和 mysql socket
eval "$(python3 rook_isolated.py env chiefiso)"   # 直接以 chiefiso 运行 rook-chat
python3 rook_isolated.py stop [--mysql]
```

状态写在 `/tmp/chief-rook-isolated/state.json`。每次启动的端口都会变，以这个文件为准。
`start` 会为每个用户生成 `/tmp/chief-rook-isolated/bin/node-<user>`。这个包装只给 rook-chat 进程设置 fixture HOME 和 preload，hc 和 Chief CLI 仍使用真实 HOME。Chief 接入的方式是产品自己的 `rook-account` 配置：

```sh
chief-time rook-account chiefiso --script /code/b/rook-chief-kanban-20261209/skills/rook-chat/scripts/rook-chat.mjs \
  --node /tmp/chief-rook-isolated/bin/node-chiefiso --allow send --allow launch [--allow accept]
```

## 复现命令

```sh
cd skills/chief-time/tests
python3 -m unittest                                    # 全量；隔离和端到端用例在缺环境时跳过
mysql -S /tmp/chief-rook-isolated/run/mysqld.sock -uroot -e 'CREATE DATABASE IF NOT EXISTS `rook_test_chief_ci`'
CHIEF_ROOK_CHECKOUT=/code/b/rook-chief-kanban-20261209 ROOK_TEST_MYSQL_SOCKET=/tmp/chief-rook-isolated/run/mysqld.sock \
  ROOK_TEST_MYSQL_DATABASE=rook_test_chief_ci python3 -m unittest test_rook_real_api -v
CHIEF_ROOK_ISOLATED=/tmp/chief-rook-isolated CHIEF_E2E_HC=1 python3 -m unittest test_rook_cli_e2e -v
```

`test_rook_real_api` 会自己起一个服务进程，所以要用和共享服务不同的库。`test_rook_cli_e2e` 复用共享服务。它会通过 hc 启动一个真实 Claude Code 终端作为 Chief，并在 Rook 门禁放行后启动一个真实 Worker 终端；两者都在测试结束时 kill。

## 实测结果（2026-12-09）

全量单元套件：133 个用例，`OK (skipped=17)`。跳过的 17 个就是下面这些需要真实环境的用例。

`test_rook_real_api`，16/16 通过：

| 用例 | 证明的行为 |
|---|---|
| delegated_goal_becomes_rook_todo_only_after_rk_id_and_survives_crash | 委托超出用户授权范围会被拒绝；create 回执丢失后进程重启，同一个 requestId 重放，Rook 上只有一个 Task；拿到 RK-ID 之前没有 Todo；旧本地 Todo 不能派发 |
| details_patch_lost_between_create_and_plan_resumes_from_persisted_spec | 建卡后详情 PATCH 丢失：planning 阶段派发被阻止，读回不重发，之后从持久化的 Spec 恢复到 ready |
| long_spec_is_rejected_without_truncation_or_effect | 超长 Spec 被拒绝、不截断，不留下 intent 和 action |
| over_long_delegation_is_rejected_before_any_rook_effect | 用户原话超过 2000 字的活动消息上限时，在写 Rook 之前被明确拒绝，不截断 |
| automatic_chief_cannot_confirm_its_own_spec_change | 自动 Chief 用 `rook-update` 改 criteria 等用户字段被拒绝，不写任何 action；只改 plan 时成功，且 Spec 版本和确认状态不变 |
| user_delegation_is_mirrored_verbatim_into_rook_once | 用户原话作为一条 messageTask 写进 Rook activity，receipt 记录 activity id 和 sha256；重跑 advance 不会重复写入 |
| user_edit_before_the_provenance_message_blocks_the_spec_patch | 建卡后、原话消息前用户先改了 Spec：原话仍补写，但详情 PATCH 被判为 Task 已变更而阻止，用户的修改不被覆盖 |
| spec_versions_bind_dispatch_and_reviews | 用户直接在 Rook 改 criteria 后，已 prepared 的派发被拒；确认旧版本被拒；A→B→A 得到新版本号，旧确认和旧 review contract 都失效；每个 revision 只发一个事件 |
| spec_change_rejects_queued_reply_and_binds_human_composer_to_its_version | 旧 Spec 下排队的 Chief 答复被取消，确认新 Spec 后也不复活；人工 composer 在 Rook 失联时仍可发送，但 Spec 变了之后，按旧版本写的消息被取消并通知用户 |
| details_patch_readback_distinguishes_not_landed_applied_and_superseded | 不确定的 PATCH 只读回：未落地保持 unknown；被他人覆盖判为 superseded；回执丢失但目标成立判为 target_observed |
| native_collaboration_wakes_on_human_activity_and_completion_needs_rook_done | 无变化不唤醒；Chief 自己的写入按 ledger eventId 过滤；同一 SSO 账号下人直接留言会唤醒；claim、question→reply、deliver→return→再交付→accept；Rook 没到 done 之前 Todo 不能完成 |
| rook_activity_wakes_only_its_own_topic_and_reply_links_to_the_question | 两个 Topic 各有一条 Rook Task：Worker 在 A 上提问，poll 只为 A 生成 inbox 事件，B 没有；唤醒只包含 A 的事件；Chief 的 reply 在 Rook activity 里 `replyTo` 指向被回复的 question id |
| blocked_wait_is_released_by_a_real_rook_question_not_by_an_unchanged_poll | 目标阻塞等待时，Rook 板无变化的 poll 不生成事件、不准备唤醒；真实 question 到达后唤醒只包含该 Topic，等待被释放 |
| dns_and_sso_failures_mark_unavailable_never_missing_or_created | DNS 和 401 只把关联标成不可用，不当作 Task 不存在或创建成功；每次失联只发一个事件；DNS 下的创建记为 absent，不产生 Todo |
| unknown_writes_never_replay_under_another_account_or_lost_authority | 有未决写入时不能更换账号；不会以另一个账号或失去授权后重放 |
| schema_v7_fences_rc6_and_survives_export_import | 导出导入后 Rook 缓存被围栏，必须在新主机重新读取 Rook |

`test_rook_cli_e2e`，1/1 通过：在真实 hc 绑定的 Chief 终端里，经由 CLI 完成用户 `say` 委托 → `rook-create`（create 回执丢失）→ `rook-advance` 到 ready（Rook 上只有一个 Task，activity 里是用户原话）→ 自动 Chief 用 `rook-update` 改 criteria 被拒 → 用户用同一 SSO 改 Spec criteria → `launch` 被拒且没有启动终端 → 用旧版本 `rook-confirm-spec` 被拒 → 确认新版本 → `launch` 真实启动 Worker 终端 → `rook-act message` 写入 Rook activity。Worker 账号随后 claim 并在 Rook 提问，Chief 的 `rook-sync` 读到该 question，`rook-act reply --reply-to` 写回的 activity `replyTo` 指向问题。非 Chief 终端执行 `rook-create` 会被拒绝。

## Spec 版本口径

Spec 版本是 `sha(title, description, criteria, relatedUrl)@Rook revision`。`plan` 和 `evidence` 是 Chief 的进度记录，不属于用户 Spec，改动它们既不改变版本，也不会作废旧 review。自动 Chief 的 `rook-update` 只能改 plan 和 evidence；criteria、description、title、priority、relatedUrl、projectId 被拒绝，要改先 `ask` 用户。用户原话在建卡的 `advance` 里以一条 ledgered `messageTask` 写进 Rook activity，receipt 记录 activity id 和 sha256；超过 2000 字在写 Rook 前拒绝，不截断。

另有一个单元用例 `test_rook_schema` 用 Rook 形状的回复证明：Rook 把已 done 的 Task 重新打开时，本地已完成的 Todo 会重开并发出 `rook.reopened`。隔离环境无法重开 done 的协作 Task，所以这一条没有真实 API 证据。RC6 拒绝 v7 Profile 的用例直接解包 `acbb176` 的源码来运行。

## 已知缺口

- `rook-account --on <machine>` 远端执行（包括远端脚本 hash）还没用真实 hc 跑过。
- rook-chat 不提供 authorizeAgent。Worker 若直接写 Rook，归属会落在用户本人名下；当前 Worker 不经 Chief 写 Rook。
- receipt 只记录 taskLink（multica 文字链接），不记录实际 origin。隔离和生产靠 `rook_account` 的 script、node、machine 区分。

## 生产主机：未验证，单列

- Linux `lemon_32t`：原生脚本只读调用返回 `multica_dns_unavailable`（主 Agent 现场证据）。
- Mac：域名和 `/healthz` 正常，现有 SSO 返回 `401 authentication_required`（主 Agent 现场证据）。
- 本轮没有重试生产调用，也没有在生产 Rook 上写入。这两项要等主机网络或 SSO 修复后由现场验收单独核实。
