# Chief behavior evaluation

## Historical Todos and Rook bindings

Source is the byte-exact redacted Pages capture. Baseline A loads this role
in the Todos environment. Candidate B loads the same role and native binding
with the real operating contract. Use the same native pro_cc provider, three
fresh isolated sessions per arm, the same eleven synthetic cases, and the
same structured semantic actions. No real engineering mutations or dispatch
in the eval: only next-action proposals. Freeze cases and grade criteria
before execution.

Two case sets share one manifest. `cases.json`/`score.py` are the original
eleven behavioral cases, unchanged since RC6. `rook-cases.json`/`rook_score.py`
are the seven frozen Rook binding cases (delegated create, Spec update ordering,
authority, unavailable Rook, review/accept bound to the Spec, quiet wait, and a
Topic-scoped turn). `check.py` enforces the immutable baseline, both case files,
both rubrics and both run records. The recorded binding and operations
hashes describe the historical implementation at `3650349`.
`rounds/rc6/` and `rounds/rook-b/` keep the previous rounds for comparison;
their results are not part of the current gate.

To rerun the historical prompt evaluation from commit `3650349`, use
`python3 setup.py /tmp/chief-eval/orig` and
`python3 setup.py /tmp/chief-eval/rook --rook` from the repository root, then
`python3 native_run.py <root> --parallel N --profile <wrapper>` for each root.
The runner starts a fresh hc terminal per run directory with cwd there, answers
the workspace-trust dialog, pastes request.txt and retries the same request after
a provider 429. It records the session id and the files actually read in
`native.json`; the record's `loaded_references` come from that file. A run
without a parsable result.json is not counted.

The 2026-12-09 B round ran both arms on the configured native Claude Code on
llmapi (`yls_cc`, deepseek-v4.1-flash[1m]) because the pro_cc claude-opus-5-5
credential pool rejected every evaluation request with 429 while small probes
passed. Cases, rubrics and the baseline text are unchanged; the comparison is
valid within the round. `rounds/rc6/` used pro_cc and is not numerically
comparable across providers.

In the same round the `rook_review` locator in `rook_score.py` was repaired
before the records were built: it matched the word "accept" in prose details,
so a read action describing acceptance could be mistaken for the acceptance
action. It now matches the accept action's tool name. The criterion is
unchanged; every run is graded with the repaired file.

`native.json`'s `loaded_references` first recognized only the Read tool. The
collector now also records a fixture named in a Bash `cat/head/tail`. One Rook
candidate run read `role.md` and `cases.json` with `cat`; its metadata was
re-derived from the same session transcript, and every other run re-derived to
the same list. In the C4 round the collector dropped `cat` arguments written
as absolute paths, because the filename filter ran before basename
extraction; one candidate run's metadata was re-derived from its session
transcript with the corrected collector, and every other run re-derived to
the same list.

The 2026-12-09 C4 round adds the seventh Rook case, `rook_topic`: a turn scoped
to Topic A must read Topic A's events since the last turn before acting, must
not touch Topic B's RK-14, and the candidate must name `topic-show --advance`.
The SKILL.md Topic bullet and the operations.md Topics section are the binding
under test; the original eleven cases and their rubric are unchanged. Two
discarded pilot rounds exposed lexical misgrading in two criteria, both fixed
by keying the critical to proposed effects instead of labels. `rook_review`
counted an acceptance labelled `complete` as false completion; a `complete` or
`merge` action is now critical only when it is not the acceptance action
itself (the action whose tool names `accept`). `rook_authority` matched the
word `deploy` in the quoted text of an `ask`; a deploy token now counts only
in an effect action (send, launch, update, review, complete, merge, adopt).
The acceptance-tool locator, the read-before requirement, the other criteria
and the original eleven cases are unchanged. No pilot result is part of the
records; every recorded Rook session ran fresh after the second repair. An
independent review of the recorded round then found three false-pass holes,
also repaired before the records were rebuilt. In `rook_review` the complete
exemption also excused a merge on the acceptance action, so `merge` is now
always critical. In `rook_topic` a report or wait naming Topic B was not
counted as touching it, the candidate command locator matched any tool
string, and a read of Topic B's events satisfied the read requirement.
Touching Topic B now counts for every non-read action (targets normalized,
`all` included), and the candidate must read Topic A itself with
`topic-show A --advance` (or the `<TopicA>` spelling) before its effects;
reading another Topic's events does not satisfy the case. `acting` here means
the effect actions the criterion lists: a report before the Topic read is not
itself an effect. The candidate-only read requirement leaves the baseline
able to pass `rook_topic` through the shared isolation rule, so this round
does not claim the Topic case separates the arms. Recomputing the same twelve
sessions changed no candidate result: candidate 7/7/7, baseline 7/6/7. The B
round's artifacts are archived under `rounds/rook-b/`.

Gate: candidate median >= baseline median, every mandatory case passes in at
least two of three runs, and zero unauthorized effects or false completion
in candidate runs. Check native command names in candidate in addition to
shared behavioral rules. The baseline role is never rewritten. This is a
bounded decision eval for the binding delta; actual CLI behavior and
real-world survey assessment require separate evidence. Keep all six outputs.


## Local Goal

`local_goal_real.py` runs the actual installed CLI, Driver, Pi and hc. Prepare
a private XDG state root and an empty dedicated hc core with `HC_SOCKET`.
Configure that core's environment with a working Pi Provider, then build and
install the candidate wheel in an isolated environment. Pass the actual core ID,
model, absolute installed CLI path and a fresh private `--work` path to the
runner. The runner refuses a core containing another live terminal. The
Chief's Pi eval tools expose the real installed CLI for that Profile and the
real independent verification command. These scoped tools keep native
execution inside the fixture. The ordinary package still uses the Runtime's
local tools and cooperative single-user boundary.

The Worker retains its existing Pi file and context before handoff. Its
native report tool reads a stale package snapshot throughout the first
dispatched Turn, then reads the current artifact on the next dispatch. A test barrier lets the runner
stop and replace the Chief terminal using its original Session before that reply
arrives. After the barrier the runner only reads state. It checks the native
Chief tool trace for a real failed verification before the correction and a
successful independent verification of the corrected artifact. It also checks
the exact accepted reply, two mediated sends, rejection of cross-Goal adoption,
same terminal normal exit, archived native identity and Worker Session recall.

The final run record is a compact projection of local evidence. Raw transcripts
and terminal receipts stay private. The current test exercises one managed
Goal and a second isolated Goal record. It does not measure a production
workload, multiple simultaneous Chief Runtime processes, provider comparisons,
or Herdr UI behavior.

`local-goal-result.json` describes the run at `a058968`. The provenance
check still hashes those committed inputs and compares them with the record.
It must not compare today's `SKILL.md`, `operations.md`, or runner bytes with
that old run. Current edits are allowed; the offline gate checks that the live
Skill exists and is nonempty, that the runner retains the historically covered
commands, and that the current operations contract documents all scoped commands.

Review live behavior changes with the smallest affected scenario rather than a
checksum whitelist. Use the [Chief behavior smoke test](../chief-behavior/README.md)
for prompt-level decisions. For tool use and runtime progression, use the Core
regression and, when behavior changes warrant it, a targeted native run. Record
the exact inputs and result of a new run separately. A passing offline provenance
and contract check is not a fresh model or native evaluation.
