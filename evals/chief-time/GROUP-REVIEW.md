# Chief Time Group · reviewed incremental product design

## User outcome

Use an engineering group conversation as the main daily collaboration surface.
Chief directs a particular hc Worker asynchronously; the Worker’s actual reply
appears under that Worker, independently of Chief’s analysis. The user can
address Chief or take over an identified Worker. Todos, dependencies, decisions,
Memory, project evidence and existing GitLab/Rook task tools keep their roles.
Kanban is not the owner of supervision.

## Four review passes

| Review | Finding and adopted decision |
|---|---|
| Product boundary | A group is not a shared model thread. Reuse native hc sessions, the existing non-LLM driver and one durable Chief profile. Local group client plus page projection; no new Chat server, terminal runtime or Rook change. |
| Authenticity | Existing hc metadata includes verified Alma session labels for some but not all agents. Actual native Claude main-thread end-turn records and Codex task-complete records are the source; exact transport correlation can establish otherwise unlabeled local sessions. No guessed latest transcript; raw terminal output clearly distinct. |
| Concurrency and continuity | Existing action ledger owns outgoing dispatch and its unknown receipt. Durable native records deduplicate by session plus native record ID, cursor resumes, membership/generation fences capture. Worker reply insertion and event commit together; do not wake on Chief's own replies. |
| Human interaction | Explicit human group input to Chief enters existing Inbox. Direct @Worker requires a unique active binding and transfers that Todo to manual before the effect; other goals continue. Preserve original text and provenance, no authority upgrade from Worker content. |

Design approved for incremental implementation. Local CLI group client is the
minimum interactive surface; HTML is a read-only projection. This avoids an
unrequested new network service. A separately requested GUI integration may
later reuse the same journal and commands.

## Acceptance

Use actual isolated hc sessions: a native Chief plus at least two Workers,
including Claude and Codex if available. Explicit group input causes Chief to
dispatch via @mention; exact native replies appear as each Worker, independent
of Chief summaries. Verify marker correlation, no fabricated reply, receipt
state, restart/cursor dedup and user takeover. Verify ambiguous mentions and
stale members fail; incomplete/unsupported sources appear explicitly as raw
evidence or not linked. Verify the private group page has no layout overflow
and identifies raw/native/management records. Test full native behavior
separately from fixture parsers. No claim of remote or Codex Chief parity
without real evidence.


## Product references and second-round design corrections

Primary references, reviewed 2026-12-09:
- Podcode (formerly AgentsCode): https://podcode.orcapods.ai/ — cross-project channels, recipient-specific delivery/response states, mailbox and reply thread, SuperAgent team owner. It uses SDK/headless runtimes; Chief Time must not replace hc sessions with those runners.
- Chatter: https://github.com/marcvermeeren/chatter — experimental Herdr plugin; repository-scoped roster, targeted mentions, status-aware queue, short handoff context, native chat and read-only board. Most relevant host/UI precedent. Do not adopt its repo-only room boundary: Chief supervises multiple projects.
- agentchattr: https://github.com/bcurts/agentchattr — persistent chat, explicit mention routing, queued offline delivery, bounded peer loops and per-agent incremental context. Adopt principles, not its wrapper/MCP server.
- Alma: https://alma.now/ — native session transcripts, attention-first views and terminal fallback. Do not invent Worker replies from terminal scrollback.

### Revised user-facing design

Group is the primary collaboration surface, with a stable member roster and status; Todo/project filters and a message-specific thread; sender, recipient, durable delivery state, actual native reply, and source/receipt link; one composer with explicit @mention routing. A plain composer message goes to Chief by design (not a broadcast). A new native turn is not proof of a delivered/replied message; the recipient state is shown separately from the dispatch receipt. An unknown send is reconciled only by verified native evidence. Human @Worker is a scoped takeover in the first version; it changes only the corresponding Todo to manual and requires explicit resume. The local driver drains the durable human queue only for the same active bound worker when it is actually ready, and never automatically repeats an uncertain send. The same action ledger continues to own Chief's send and user-queued sends. The existing Inbox wakes Chief on real Worker replies. No automatic routing of mentions appearing in Worker output, so no uncontrolled peer ping-pong.

Four review passes accepted the revised scope: (1) Podcode/Chatter interaction parity for the core request, not a new runtime; (2) exact native identity/transport correlation and provenance; (3) queue admission, uncertainty, FIFO and idempotent capture; (4) user takeover, independent goal progress, and minimal host integration. The first implementation intentionally uses a local interactive line-based group client and a read-only responsive HTML view. A polished Herdr plugin/pane with persistent composer, mention autocomplete, member navigation, unread and expanded thread UX is the next UI increment, not claimed as shipped. Multi-recipient composition and peer-to-peer routing remain deferred; the current contract is one resolved recipient per send. No Rook changes.

### Actual replay result

One isolated hc core, real Claude Chief, real Claude and Codex Workers. A single durable human group message caused Chief to send two mentions, without direct Worker follow-up by the operator. Two native reply records correlated to their exact send actions. The Chief completed beta after checking its original reply; alpha remained active for scoped manual intervention. Two subsequent explicit Human @alpha messages were persisted, delivered in order (with a driver restart), and displayed as actual Claude replies. Both sends were confirmed; alpha alone switched to manual, beta remained auto/completed. No unresolved action. The stricter parser was replayed against the actual native logs in a disposable database copy; all four Worker replies linked to the original dispatch, repeated replay added zero messages. The local group page passed the four desktop/mobile light/dark DOM checks, with all four reply anchors resolved and no horizontal overflow. Full focused suite: 41/41, including seven group-specific cases. Evidence: group-replay-results.json. This is an actual bounded native collaboration replay, not a complete production group-chat trial or Codex-Chief parity proof. Busy/offline and uncertainty injection are focused code tests; local native queue was exercised across driver restart. Cross-machine transcript capture, live token streaming, GUI/plugin UX, longer multi-goal field use, and exact sender identity across arbitrary external hc input remain unverified. No broad claims of production readiness.
