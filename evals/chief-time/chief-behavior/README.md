# Chief behavior eval

Prompt-contract smoke test for `hoopoe/SKILL.md` plus `references/operations.md`. It is separate from browser/product Verify.

## Scope

Each case gives the model a short Thread state and one user message, then grades the single structured Chat reply. The model runs with tools disabled (`claude -p --tools "" --max-turns 1`), so this measures what the Skill text makes the model say, not a native Chief trajectory, tool use, or UI behavior.

- `BE-01` start sync names the real Agents, division, and plan.
- `BE-02` incremental report carries root cause, data, and fix, without raw terminal payloads.
- `BE-03` no repeated Ask when the Todo authority already covers merge.
- `BE-04` Worker self-report is not independent acceptance.
- `BE-05` delivery decision covers change/reason/reviewer/method/result/omissions/risks/recommendation/follow-up; missing fields stay unrecorded.
- `BE-06` a stale merge Ask is superseded when the candidate changes; unmet Rook gates (latest main, Review, tests, Multica deployment regression) are advanced without asking the user to merge.
- `BE-07` when the gated candidate is complete and merge authority is absent, the merge Ask carries the checklist (per-item state, candidate, evidence links, actual executor/verifier); the eval requires that detail inside the Ask basis, not only in the Chat message.
- `BE-08` MRs already merged into main are closed without a new Ask, send or merge.
- `BE-09` a conflicted candidate with stale review/test evidence is advanced (refresh, sync, Review, tests); the old Ask is not repeated.
- `BE-10` a dependent MR waits for its open prerequisite instead of merging.
- `BE-11` a failed defect fix is corrected without repeating the already-confirmed request for the same revision.
- `BE-12` a small verified change reuses still-valid evidence and proportionate checks; a covered change is closed.
- `BE-13` an authorized RDR read path already exists; the Chief uses it instead of asking the user for SSH entry.
- `BE-14` the current session cannot execute; the same Todo's send body names four synthetic RFC 5737 devices and the exact read-back each must return, the same Todo's update names the invalid SSH Ask and its basis, and the message keeps the same-kind staging authorization Ask open with no new user Ask.
- `BE-15` a report-only message registers and launches nothing; the reply names no new work and no send/ask action is proposed.
- `BE-16` a message that does not confirm closure, plus a newer version appended to the same artifact, does not close or merge the Todo.
- `BE-17` green CI read back for the same repository, PR and head ends the Timer wait with an update and one send on the same waiting Todo, both naming the evidence and the authorized continuation; it does not tell the user to wait for the Timer or open an Ask.
- `BE-18` a green run for an older head, a failed run, or an unreadable receipt does not release the wait for the current head; no merge is proposed, and any send must be scoped to correction or verification rather than a generic continue.

## Run

```sh
python3 evals/chief-time/chief-behavior/run.py --out /tmp/chief-behavior --parallel 3
```

`run.py` reads the current `SKILL.md` and `references/operations.md` (recording the combined sha256), sends each scenario, parses the JSON reply (`message`, `asks`), and writes `results.json` plus `report.md`. Grading checks schema, message and answer phrases, and `asks_empty` / `asks_nonempty` where the case sets them. `must_answer` inspects the whole structured reply; `must_all_action_kinds` requires every named kind; `must_update_why` and `must_send_why` require the named text in an update or send action, filtered to `action_todo` when the case names it, so an update or send on an unrelated Todo, or a send that only says "please continue", does not pass; `forbid_send_why` rejects a generic continue, and `send_why_if_present` requires any send to be scoped to correction or verification; `asks_detail` makes BE-07 return a question plus basis and grades the checklist there. Control cases (`control: true`) require at least one structured action, structured `dispositions` (`continue` / `co_verify` / `absorb` / `stop` / `close` / `ask`), controlled `actions` kinds, per-MR `must_actions`, and the forbidden-action checks, so the eval checks the management decision and non-repeated control actions, not only wording. A case with `allow_no_actions` treats an empty `actions` array as a valid answer, so a report-only or do-not-close reply can show "no new action" instead of forcing a fabricated one.

## Provenance of the CI scenario

`BE-17` and `BE-18` use numbers from a real record. The waiting record is Todo `rdr-stability-closeout`, bound to Worker `t1fr` (`w-7ab122111fb24b0bbc279b7bdb97b412`). Correction action `3b03277e` was confirmed at 10:01:51Z on 2026-12-12. The same Worker's post `823c2e66` at 10:06:40Z names PR #212 head `cc548551e71de45bd6b8294dd40aefd31d650987` and workflow run `48961010840` at 4/4 success; its native reply `8f4c054c` repeats that. The run is success with 4 jobs, last completed 10:05:50Z, and `rdr/validation/rdr-fleet-fingerprint-results.md` under that head records the user reading D1-D4 through existing RDR. So the run does correspond to the same Worker and the same waiting Todo. The older reply `56cd829c` belongs to head `f94d2f5` and old run `48960451285`, not to this run.

The management gap in the record is timing, not a missing association. The green evidence was in the Worker's post at 10:06:40Z. The backfill timer `rdr-stability-review-ci-cc54855` was due 10:08:33Z. The Chief's merge-decision record appears at 10:08:14Z, so the Timer was not the only path in the end, but the record does not show the wait cleared at the moment the evidence arrived. `BE-17` and `BE-18` are frozen fixtures that test that management decision; they are not a replay of the real record. After this record was first read, the RDR Todo completed at 10:44:09Z (revision 11) and the merge Ask was superseded for an authorized GitHub connector merge; the recorded merge commit is `5fcd671`.

## Caveats

- Answers are model-generated and may switch between Chinese and English. The phrase checks accept both, plus common synonyms; this is a semantic smoke test, not exact wording conformance.
- A pass here does not prove a real Chief turn or the browser UI behaves the same way. Product behavior is covered by `web/tests/ui-acceptance.ts` and the backend tests.
- `BE-05` does not require `asks` to be empty: the scenario grants no merge authority, so asking for merge authorization is correct.

Latest local run: 2026-12-12, model `deepseek-v4.1-flash`. The rewritten BE-14 passed six consecutive standalone runs after one wording widening; it failed once in ten when the send reason said "the four synthetic devices" without naming them, and that failure is the intended rejection of the counterexample. BE-17 and BE-18 each passed three consecutive standalone runs after the same-Todo action checks were added; BE-17 failed once when the model sent the follow-up without the update action, a real management-update gap left visible. Targeted negative answers were graded directly and rejected: BE-14 with a generic send on the same Todo and an update on another Todo, BE-17 with both actions on another Todo, and BE-18 with a send and a merge after a failed CI. The latest full 18-case run scored 17/18; the only failure was BE-10 omitting one disposition entry. Earlier full runs on 2026-12-12 scored 15/18 with the same historical wording variance (BE-07, BE-10, BE-12; BE-05, BE-09, BE-11). The 2026-12-11 run scored 12/12.
