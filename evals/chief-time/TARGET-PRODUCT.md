# Chief Time target product and acceptance review

## Product contract

Chief Time is a persistent personal engineering supervisor, explicitly invoked in a native Claude Code or Codex session. It owns ongoing progress of multiple delegated development goals. The Chief and Workers retain native independent sessions; Group Chat is the collaboration surface, Todos the goal-control surface, and Memory the durable knowledge surface. Direct user access to Workers remains available. It must diagnose, correct, delegate, independently verify and continue, not merely relay Worker reports or wait for user polling. Only genuine scope/authority decisions interrupt the user.

Rook Kanban, GitLab Issue/MR, Git, RDR, Pages and project evidence are existing tools and references, not the canonical Chief management state. No modifications to Rook, no new model execution runtime, no Northstar dependency and no duplicate chat server.

## Reference choices

| Reference | Adopt | Reject / rationale |
|---|---|---|
| Podcode SuperAgent (https://podcode.orcapods.ai/) | Cross-project supervisor, task assignment, recipient state, mailbox, threads and reply review | Do not replace the existing native sessions with SDK/headless workers |
| Chatter (https://github.com/marcvermeeren/chatter) | Herdr group chat, directed mentions, member roster, unread and native context | Experimental interaction reference, not a production reliability claim; no same-repository restriction |
| Orca (https://orca.dev/) | Worktree isolation and native terminal access | Do not build another IDE |
| Alma (https://alma.now/) | Native reply rendering and return to terminal | Do not replace Herdr |
| agentchattr (https://github.com/bcurts/agentchattr) | Persisted messages, threads and recipient state | Do not add an independent chat server or runtime wrapper |
| Anthropic always-on agents (https://claude.com/resources/articles/building-always-on-agents) | Inbox, Timers, Memory, Permissions, Outbox | Use existing local execution and authorization |

## Architecture review decisions

1. Product: Group Chat is the main interface. Todos remain independent of any Issue/Kanban workflow. Herdr mod provides native input, member navigation, threads, unread and decision cards.
2. Ownership: SQLite Chief Store owns scope, logical members, goal state, decisions, wake claims and action receipts. Native runtime and hc own actual execution, identity and replies. Existing hc-session is the native session directory. Chief only persists logical bindings and their history. Exact Claude lookup or verified native label may establish native identity; unique existing chief.member ownership may identify a replacement; same directory/title or latest file alone may not authorize adoption.
3. Continuity: generation fences old Chiefs, route epochs fence stale bindings, same-member never-invoked mail may follow a replacement, unknown or sent effects do not get blindly replayed. Correlation is checked against actual original native input; unverified screen output never becomes an assistant reply. A fresh native conversation receives goal/evidence context rather than a replay of old dispatched instructions.
4. Control: the wake is notification, not authorization. Independent eligible goals continue; manual/paused scopes remain untouched. Existing Verify and actual artifacts/tests establish acceptance. No automatic merge/deploy or new authority is inferred.
5. Release: review the actual native replay, code regressions, finite models and native UI separately. A controlled local release must not be described as full production acceptance.

## Acceptance matrix

| Capability | Evidence | Status |
|---|---|---|
| Multi-goal delegation, correction, independent acceptance, dependency and user decision gates | product-replay-results.json; two actual Git worktrees; 4/4 automatic goals completed, manual goal untouched, 200/200 independent generated cases | Passed isolated engineering replay |
| Group send/reply, human takeover, ordering, deduplication | group-replay-results.json and target-product-replay.json; genuine Claude and Codex replies | Passed isolated native replay |
| Logical Worker and Chief replacement | target-product-replay.json; t2 to t5 and t1 to t7, same logical IDs, preserved memory/goals/mail, generation fence | Passed native replacement with test-operator-launched sessions |
| Exact hc-session lookup and conflict fencing | actual installed directory inspected; focused tests exercise exact/ambiguous/unavailable cases; real replacement uses stable member label when wrapper has no exact mapping | Verified component and native ownership route; not full native exact-ID migration |
| Durable message retry and native record capture | one action for repeated client message ID; 7 actual records reparsed, zero inserted on repeat; no unresolved actions | Passed |
| Native graphical interface | Herdr check and actual Mac app render of Linux fixture group; native input and decision controls use the same tested CLI | Native render passed; full GUI interaction replay remains |
| Remote transcript access | Mac hc exec reads actual replacement Worker reply from a Linux host using shared native_reader | Component passed; complete multi-host supervision remains |
| Recovery invariants | 50 focused tests; ChiefRoute finite model 41 states, 115 steps, 9 rules | Passed within checked scope |
| Native Codex Chief | Earlier Linux bwrap and Mac missing vendor executable | Environment-blocked; Codex Worker passed |
| Unattended host reboot/service start | Replacement sessions and Driver restart supplied by test operator | Not verified |
| Sustained real user goals, GitLab/Rook action integration, authorized merge | No real project scope changed; no merge authorized | Field trial / integration evidence required |
| User management cost improvement | No representative field trial | Not measured |

The initial release is a Claude Code-first, opt-in Herdr product for controlled use. Single-recipient directed sends are intentional; no broadcast fanout or token-by-token mirroring. Unknown effects remain visible and fenced; the system is cooperative, not an OS authorization sandbox. Reviews above are implementation/design self-reviews, not independent external approval.
